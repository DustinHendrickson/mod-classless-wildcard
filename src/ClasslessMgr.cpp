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
 */

#include "ClasslessMgr.h"
#include "Chat.h"
#include "Config.h"
#include "Creature.h"
#include "CreatureAI.h"
#include "DBCStores.h"
#include "GameTime.h"
#include "ObjectAccessor.h"
#include "TemporarySummon.h"
#include "DatabaseEnv.h"
#include "Log.h"
#include "Item.h"
#include "Mail.h"
#include "ObjectMgr.h"
#include "Group.h"
#include "Pet.h"
#include "Player.h"
#include "Random.h"
#include "World.h"
#include "SharedDefines.h"
#include "SpellAuraEffects.h"
#include "SpellAuras.h"
#include "SpellInfo.h"
#include "SpellMgr.h"
#include "StringConvert.h"
#include "StringFormat.h"
#include "Tokenize.h"
#include "WorldPacket.h"
#include "WorldSession.h"
#include <algorithm>
#include <set>

using namespace ClasslessWildcard;

namespace
{
    constexpr char MSG_PREFIX[] = "|cff00ccff[Classless]|r ";

    std::string SpellName(uint32 spellId)
    {
        if (SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId))
            if (info->SpellName[0])
                return info->SpellName[0];
        return "Unknown";
    }

    void Msg(Player* player, std::string const& text)
    {
        ChatHandler(player->GetSession()).SendSysMessage(std::string(MSG_PREFIX) + text);
    }

    // Does this level teach rank i of the line? Rank 1 always, the rest at their
    // level. A line with low ranks teaches them only until its first stock rank
    // is reached: from there the stock ranks stand in for them, and teaching
    // both would put two chains of the same spell in the book.
    bool RankTaught(AbilityEntry const& e, size_t i, uint8 level)
    {
        if (i < e.lowRanks && e.lowRanks < e.rankLevels.size() && e.rankLevels[e.lowRanks] <= level)
            return false;
        return i == 0 || e.rankLevels[i] <= level;
    }

    // A title as it reads on this character's name ("Arthas the Reborn"),
    // in the client's own language where the row has one. Empty if the
    // title is not loaded.
    std::string TitleText(Player* player, uint32 titleId)
    {
        CharTitlesEntry const* title = titleId ? sCharTitlesStore.LookupEntry(titleId) : nullptr;
        if (!title)
            return "";
        char const* fmt = title->nameMale[player->GetSession()->GetSessionDbcLocale()];
        if (!fmt || !*fmt)
            fmt = title->nameMale[LOCALE_enUS];
        std::string text = fmt ? fmt : "";
        std::size_t const at = text.find("%s");
        if (at != std::string::npos)
            text.replace(at, 2, player->GetName());
        return text;
    }

    std::vector<uint32> ParseUintList(std::string const& value)
    {
        std::vector<uint32> out;
        for (auto const& tok : Acore::Tokenize(value, ',', false))
            if (Optional<uint32> v = Acore::StringTo<uint32>(tok))
                out.push_back(*v);
        return out;
    }

    Rarity RarityFromTalentRow(uint32 row)
    {
        if (row <= 1) return Rarity::Common;
        if (row <= 3) return Rarity::Uncommon;
        if (row <= 5) return Rarity::Rare;
        if (row <= 7) return Rarity::Epic;
        return Rarity::Legendary;
    }

    AbilityType ClassifyAbility(SpellInfo const* info, bool passive)
    {
        if (passive)
            return AbilityType::Passive;
        if (!info)
            return AbilityType::Utility;
        for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
        {
            SpellEffectInfo const& eff = info->Effects[i];
            if (eff.Effect == SPELL_EFFECT_HEAL || eff.Effect == SPELL_EFFECT_HEAL_PCT
                || eff.Effect == SPELL_EFFECT_HEAL_MAX_HEALTH
                || (eff.Effect == SPELL_EFFECT_APPLY_AURA
                    && (eff.ApplyAuraName == SPELL_AURA_PERIODIC_HEAL || eff.ApplyAuraName == SPELL_AURA_OBS_MOD_HEALTH)))
                return AbilityType::Heal;
        }
        switch (info->DmgClass)
        {
            case SPELL_DAMAGE_CLASS_MELEE:  return AbilityType::Melee;
            case SPELL_DAMAGE_CLASS_RANGED: return AbilityType::Ranged;
            case SPELL_DAMAGE_CLASS_MAGIC:  return AbilityType::Spell;
            default:                        return AbilityType::Utility;
        }
    }

}

char const* ClasslessWildcard::RarityName(Rarity r)
{
    switch (r)
    {
        case Rarity::Common:    return "Common";
        case Rarity::Uncommon:  return "Uncommon";
        case Rarity::Rare:      return "Rare";
        case Rarity::Epic:      return "Epic";
        case Rarity::Legendary: return "Legendary";
        default:                return "Unknown";
    }
}

char const* ClasslessWildcard::RarityColor(Rarity r)
{
    switch (r)
    {
        case Rarity::Common:    return "|cffffffff";
        case Rarity::Uncommon:  return "|cff1eff00";
        case Rarity::Rare:      return "|cff0070dd";
        case Rarity::Epic:      return "|cffa335ee";
        case Rarity::Legendary: return "|cffff8000";
        default:                return "|cffffffff";
    }
}

ClasslessMgr* ClasslessMgr::instance()
{
    static ClasslessMgr instance;
    return &instance;
}

// -------------------------------------------------------------------------
// Config
// -------------------------------------------------------------------------

// Reads the ArmorWeight.<Armor>.<Effect> values; defined beside the table of
// armor weights below, which is what names the keys.
static void LoadArmorWeightValues(Config& cfg);

void ClasslessMgr::LoadConfig(bool /*reload*/)
{
    cfg.enabled = sConfigMgr->GetOption<bool>("ClasslessWildcard.Enable", true);
    cfg.announce = sConfigMgr->GetOption<bool>("ClasslessWildcard.Announce", true);
    cfg.defaultMode = sConfigMgr->GetOption<uint8>("ClasslessWildcard.DefaultMode", 0);
    cfg.allowModeChoice = sConfigMgr->GetOption<bool>("ClasslessWildcard.AllowModeChoice", true);
    cfg.modeChoiceDeadline = sConfigMgr->GetOption<uint8>("ClasslessWildcard.ModeChoiceDeadline", 2);

    cfg.includeDeathKnight = sConfigMgr->GetOption<bool>("ClasslessWildcard.IncludeDeathKnight", true);
    cfg.dkEarlyLevels = sConfigMgr->GetOption<bool>("ClasslessWildcard.DeathKnight.EarlyLevels", false);
    cfg.includeRacials = sConfigMgr->GetOption<bool>("ClasslessWildcard.IncludeRacials", false);
    cfg.includePassives = sConfigMgr->GetOption<bool>("ClasslessWildcard.IncludePassives", true);
    cfg.respectLevelReqs = sConfigMgr->GetOption<bool>("ClasslessWildcard.RespectLevelRequirements", true);
    cfg.trainerTaughtOnly = sConfigMgr->GetOption<bool>("ClasslessWildcard.TrainerTaughtOnly", true);

    cfg.starterKitEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.StarterKit.Enable", true);
    cfg.starterKitStripEquipped = sConfigMgr->GetOption<bool>("ClasslessWildcard.StarterKit.StripEquipped", true);
    cfg.starterKitBag = sConfigMgr->GetOption<uint32>("ClasslessWildcard.StarterKit.Bag", 5573);
    auto parseKit = [](std::string const& list, std::vector<std::pair<uint32, uint32>>& out)
    {
        out.clear();
        for (std::string_view piece : Acore::Tokenize(list, ',', false))
        {
            std::vector<std::string_view> kv = Acore::Tokenize(piece, ':', false);
            Optional<uint32> id = kv.size() >= 1 ? Acore::StringTo<uint32>(kv[0]) : std::nullopt;
            Optional<uint32> cnt = kv.size() >= 2 ? Acore::StringTo<uint32>(kv[1]) : Optional<uint32>(1);
            if (id && *id)
                out.emplace_back(*id, cnt.value_or(1));
        }
    };
    // bag items: 2x dagger, 1H mace, 2H sword/mace/axe, staff, bow+arrows,
    // gun+shot, thrown, and a stack each of food and water
    std::string kitList = sConfigMgr->GetOption<std::string>(
        "ClasslessWildcard.StarterKit.Items",
        "2092:2,36:1,1194:1,2361:1,12282:1,35:1,2504:1,2512:200,2508:1,2516:200,25861:200,4540:20,159:20");
    parseKit(kitList, cfg.starterKitItems);
    // auto-equipped: standard armor (shirt/pants/boots) + 1H sword + shield
    std::string equipList = sConfigMgr->GetOption<std::string>(
        "ClasslessWildcard.StarterKit.Equip",
        "38:1,39:1,40:1,25:1,2362:1");
    parseKit(equipList, cfg.starterKitEquip);

    cfg.excludedSpells.clear();
    for (uint32 id : ParseUintList(sConfigMgr->GetOption<std::string>("ClasslessWildcard.ExcludedSpells", "")))
        cfg.excludedSpells.insert(id);

    cfg.exemptAccountPrefixes.clear();
    {
        std::string prefixes = sConfigMgr->GetOption<std::string>("ClasslessWildcard.ExemptAccountPrefixes", "rndbot");
        for (auto const& tok : Acore::Tokenize(prefixes, ',', false))
            if (!tok.empty())
                cfg.exemptAccountPrefixes.emplace_back(tok);
    }

    // Riding: the four ranks plus Cold Weather Flying, each at the level its
    // trainer sells it. Cold Weather Flying is the odd one out -- it grants no
    // skill, it is the permission the server checks before letting anyone fly
    // in Northrend -- but it is bought from the same trainer, so it belongs in
    // the same list.
    cfg.callPetSpell = sConfigMgr->GetOption<uint32>("ClasslessWildcard.CallPetSpell", 883);
    cfg.ridingEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.Riding.Enable", true);
    parseKit(sConfigMgr->GetOption<std::string>("ClasslessWildcard.Riding.Grants",
        "33388:20,33391:40,34090:60,54197:68,34091:70"), cfg.ridingGrants);

    // Runeforging on the same terms, at the levels the Death Knight trainer
    // sells each rune: Razorice and Cinderglacier 55, Spellshattering and
    // Spellbreaking 57, Lichbane 60, Swordshattering and Swordbreaking 63,
    // Fallen Crusader 70, Stoneskin Gargoyle and Nerubian Carapace 72. With
    // DeathKnight.EarlyLevels on they are spread like the Death Knight's other
    // abilities (DeathKnightLevel). Runeforging itself (53428) is on no
    // trainer list at all -- a Death Knight gets it with the class, at 55.
    cfg.runeforgingEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.Runeforging.Enable", true);
    parseKit(sConfigMgr->GetOption<std::string>("ClasslessWildcard.Runeforging.Grants",
        "53428:55,53341:55,53343:55,53342:57,54447:57,53331:60,53323:63,54446:63,"
        "53344:70,62158:72,70164:72"), cfg.runeforgingGrants);

    cfg.teachProficiencies = sConfigMgr->GetOption<bool>("ClasslessWildcard.TeachProficiencies", true);
    cfg.armorWeight = sConfigMgr->GetOption<bool>("ClasslessWildcard.ArmorWeight.Enable", true);
    LoadArmorWeightValues(cfg);
    cfg.proficiencySpells = ParseUintList(sConfigMgr->GetOption<std::string>(
        "ClasslessWildcard.ProficiencySpells",
        // cloth, leather, mail, plate, shield, swords 1h/2h, axes 1h/2h, maces 1h/2h,
        // polearms, staves, daggers, fist, bows, guns, crossbows, thrown, wands,
        // Shoot wand (5019), Shoot bow/gun/crossbow (3018), Throw (2764), dual wield
        "9078,9077,8737,750,9116,201,202,196,197,198,199,200,227,1180,15590,264,266,5011,2567,5009,5019,3018,2764,674"));

    cfg.formKitsEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.FormStarterKits", true);
    cfg.elementalEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.Elemental.Enable", true);
    cfg.forgedEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.Forged.Enable", true);
    cfg.elementalRarityBump = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Elemental.RarityBump", 1);
    cfg.elementalRollWeightPct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Elemental.RollWeightPct", 8);
    cfg.elementalInPool = sConfigMgr->GetOption<bool>("ClasslessWildcard.Elemental.InPool", true);
    cfg.elementalShowInBrowser = sConfigMgr->GetOption<bool>("ClasslessWildcard.Elemental.ShowInBrowser", true);
    cfg.worldDropEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.WorldDrops.Enable", true);
    cfg.worldDropChance = sConfigMgr->GetOption<float>("ClasslessWildcard.WorldDrops.Chance", 1.0f);
    cfg.worldDropRareMultiplier = sConfigMgr->GetOption<float>("ClasslessWildcard.WorldDrops.RareMultiplier", 5.0f);
    cfg.worldDropHeirloomChance = sConfigMgr->GetOption<float>("ClasslessWildcard.WorldDrops.HeirloomChance", 2.0f);
    cfg.nemesisMarkedLevels = std::min<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.MarkedLevels", 2), 10);
    cfg.nemesisMarkedBonusXpPct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.MarkedBonusXpPct", 25);
    cfg.nemesisSwornLevels = std::min<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.SwornLevels", 4), 10);
    cfg.nemesisSwornBonusXpPct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.SwornBonusXpPct", 50);
    cfg.nemesisSwornCooldownMin = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.SwornCooldownMinutes", 30);
    cfg.nemesisBloodlustPct = std::min<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.BloodlustPct", 30), 90);
    cfg.nemesisIronhidePct = std::min<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.IronhidePct", 25), 90);
    cfg.nemesisSpellwardPct = std::min<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.SpellwardPct", 25), 90);
    cfg.nemesisVenomousPct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.VenomousPct", 2);
    cfg.nemesisUnyieldingPct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.UnyieldingPct", 25);
    cfg.nemesisRelentlessPct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.RelentlessPct", 5);
    cfg.nemesisWeakSchoolPct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.WeakSchoolPct", 50);
    cfg.nemesisBrittlePct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.BrittlePct", 20);
    cfg.nemesisCowardlyPct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.CowardlyPct", 30);
    cfg.nemesisWarbandCount = std::min<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.WarbandCount", 2), 5);
    cfg.nemesisVenomousSeconds = std::max<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.VenomousSeconds", 6), 1);
    cfg.nemesisUnyieldingBelowPct = std::min<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.UnyieldingBelowPct", 30), 100);
    cfg.nemesisBrittleSeconds = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.BrittleSeconds", 8);
    cfg.nemesisCowardlyFleePct = std::min<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.CowardlyFleePct", 20), 100);
    cfg.nemesisCowardlyFleeSeconds = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.CowardlyFleeSeconds", 6);
    cfg.nemesisVengeanceToFinish = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.VengeanceToFinish", 500);
    cfg.nemesisSwornVengeancePct = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.SwornVengeancePct", 150);
    cfg.nemesisTrophyMax = std::clamp<uint32>(sConfigMgr->GetOption<uint32>("ClasslessWildcard.Nemesis.TrophyMax", 4), 1, 16);
    {
        static char const* const keys[NS_COUNT] = { "", "StarHaste", "StarArmor", "StarResistance", "StarCrit",
                                                    "StarHealth", "StarPower", "StarStats" };
        static float const defaults[NS_COUNT] = { 0.0f, 0.8f, 2.0f, 6.0f, 0.4f, 1.2f, 1.2f, 0.8f };
        for (uint8 s = NS_BLOODLUST; s < NS_COUNT; ++s)
            cfg.nemesisStar[s] = std::max(0.0f, sConfigMgr->GetOption<float>(
                std::string("ClasslessWildcard.Nemesis.") + keys[s], defaults[s]));
    }

    cfg.startingAbilityEssence = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Classless.StartingAbilityEssence", 3);
    cfg.essenceStartLevel = sConfigMgr->GetOption<uint8>("ClasslessWildcard.Classless.EssenceStartLevel", 4);
    cfg.talentEssenceStartLevel = sConfigMgr->GetOption<uint8>("ClasslessWildcard.Classless.TalentEssenceStartLevel", 10);
    cfg.abilityEssencePerLevel = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Classless.AbilityEssencePerLevel", 1);
    cfg.talentEssencePerLevel = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Classless.TalentEssencePerLevel", 1);
    // Printed at every load so a stale classless_wildcard.conf shows up in the
    // worldserver log instead of as a Hero with the wrong amount of essence.
    LOG_INFO("module.classless", "mod-classless-wildcard: Classless economy: {} AE at creation, +{} AE per level from {}, "
             "+{} TE per level from {}",
             cfg.startingAbilityEssence, cfg.abilityEssencePerLevel, uint32(cfg.essenceStartLevel),
             cfg.talentEssencePerLevel, uint32(cfg.talentEssenceStartLevel));
    cfg.talentCostPerRank = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Classless.TalentCostPerRank", 1);
    cfg.talentFlatCost = sConfigMgr->GetOption<bool>("ClasslessWildcard.Classless.TalentFlatCost", false);
    cfg.refundOnUnlearn = sConfigMgr->GetOption<bool>("ClasslessWildcard.Classless.RefundOnUnlearn", true);

    {
        std::vector<uint32> costs = ParseUintList(sConfigMgr->GetOption<std::string>(
            "ClasslessWildcard.Classless.AbilityCostByRarity", "1,2,3,5,8"));
        for (size_t i = 0; i < costs.size() && i < 5; ++i)
            cfg.abilityCostByRarity[i] = costs[i];
    }

    // The starting hand is FOUR cards. The screen is built around four and the
    // number is the mechanic, not a display limit, so a larger setting is
    // clamped rather than half-dealt.
    cfg.wcStartingAbilities = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.StartingAbilities", 4);
    if (cfg.wcStartingAbilities > ClasslessWildcard::MAX_STARTING_HAND)
    {
        LOG_ERROR("module.classless",
                  "mod-classless-wildcard: ClasslessWildcard.Wildcard.StartingAbilities = {} is above the "
                  "maximum starting hand of {}; using {}",
                  cfg.wcStartingAbilities, ClasslessWildcard::MAX_STARTING_HAND, ClasslessWildcard::MAX_STARTING_HAND);
        cfg.wcStartingAbilities = ClasslessWildcard::MAX_STARTING_HAND;
    }
    cfg.wcRollStartLevel = sConfigMgr->GetOption<uint8>("ClasslessWildcard.Wildcard.RollStartLevel", 10);
    cfg.wcAbilityEveryLevels = std::max<uint32>(1, sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.AbilityEveryLevels", 2));
    cfg.wcFreeRerollLevel = sConfigMgr->GetOption<uint8>("ClasslessWildcard.Wildcard.FreeRerollBelowLevel", 10);

    {
        // Roll weight per rarity. Equal weights make every entry in the pool
        // exactly as likely; the default ladder makes a legendary roll at a
        // quarter the rate of a common.
        std::vector<uint32> weights = ParseUintList(sConfigMgr->GetOption<std::string>(
            "ClasslessWildcard.Wildcard.RarityWeights", "100,85,65,45,25"));
        for (size_t i = 0; i < weights.size() && i < 5; ++i)
            cfg.wcRarityWeights[i] = weights[i];
    }

    {
        std::vector<uint32> secs = ParseUintList(sConfigMgr->GetOption<std::string>(
            "ClasslessWildcard.Rarity.CooldownSeconds", "30,60,180,600"));
        for (size_t i = 0; i < secs.size() && i < 4; ++i)
            cfg.rarityCooldownMs[i] = secs[i] * 1000;
        std::vector<uint32> tr = ParseUintList(sConfigMgr->GetOption<std::string>(
            "ClasslessWildcard.Rarity.TalentRows", "2,4,6,8"));
        for (size_t i = 0; i < tr.size() && i < 4; ++i)
            cfg.rarityTalentRow[i] = tr[i];
        std::vector<uint32> lv = ParseUintList(sConfigMgr->GetOption<std::string>(
            "ClasslessWildcard.Rarity.LevelFloors", "25,50"));
        for (size_t i = 0; i < lv.size() && i < 2; ++i)
            cfg.rarityLevel[i] = lv[i];
    }

    {
        // Rank is the steepest thing a single roll can hand over, so it gets
        // its own ladder rather than borrowing the rarity one.
        std::vector<uint32> weights = ParseUintList(sConfigMgr->GetOption<std::string>(
            "ClasslessWildcard.Wildcard.TalentRankWeights", "100,75,50,25,10"));
        for (size_t i = 0; i < weights.size() && i < 5; ++i)
            cfg.wcTalentRankWeights[i] = weights[i];
    }

    cfg.wcTalentUpgradeBase = sConfigMgr->GetOption<uint32>(
        "ClasslessWildcard.Wildcard.TalentUpgradeBaseChance", 0);
    cfg.wcTalentUpgradePerScroll = sConfigMgr->GetOption<uint32>(
        "ClasslessWildcard.Wildcard.TalentUpgradePerScroll", 20);
    cfg.wcTalentUpgradeMaxScrolls = sConfigMgr->GetOption<uint32>(
        "ClasslessWildcard.Wildcard.TalentUpgradeMaxScrolls", 5);

    cfg.wcSynergyBaseChance = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.SynergyBaseChance", 10);
    cfg.wcSynergyIncrement = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.SynergyIncrement", 10);
    cfg.wcSynergyBanRolls = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.SynergyBanRolls", 25);
    cfg.wcScrollItemId = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.ScrollItemId", 990101);
    cfg.wcTalentEveryLevels = std::max<uint32>(1, sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.TalentEveryLevels", 2));
    // Phase for the talent roll, so it can land on the levels the ability roll
    // does not. Without it a cadence of 2 for both would stack them on the same
    // levels and leave the levels between empty.
    cfg.wcTalentRollOffset = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.TalentRollOffset", 1);
    cfg.wcRerollsPerLevel = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.RerollsPerLevel", 3);
    cfg.wcFreeScrollEveryLevels = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.FreeScrollEveryLevels", 0);
    cfg.wcFreeScrollCount = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.FreeScrollCount", 1);
    cfg.wcScrollBuyEnable = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.ScrollBuyEnable", 1);
    cfg.wcScrollBuyBaseCopper = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.ScrollBuyBaseCopper", 500);
    cfg.wcScrollBuyPerLevelCopper = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Wildcard.ScrollBuyPerLevelCopper", 500);

    cfg.urMaxRage = sConfigMgr->GetOption<uint32>("ClasslessWildcard.UniversalResources.MaxRage", 1000);
    cfg.urMaxEnergy = sConfigMgr->GetOption<uint32>("ClasslessWildcard.UniversalResources.MaxEnergy", 100);

    // Not a setting. The chassis must own a real mana pool -- Heroes cast
    // whatever they learn and a great many of those spells cost mana or a
    // percentage of base mana -- and changing it re-converts every character
    // and shifts their base stats. Paladin is what the module is built around:
    // real base mana, spirit regeneration, plate base armour, and no forms,
    // stances or runes to suppress. Rage and energy are layered on top by the
    // universal-resource system, so a Paladin-chassis Hero still pays rage for
    // Bloodthirst and energy for Sinister Strike.
    cfg.chassisClass = CLASS_PALADIN;

    cfg.usMeleeAPPerAgi = sConfigMgr->GetOption<float>("ClasslessWildcard.UniversalStats.MeleeAPPerAgility", 1.0f);
    cfg.usRangedAPPerAgi = sConfigMgr->GetOption<float>("ClasslessWildcard.UniversalStats.RangedAPPerAgility", 1.0f);
    cfg.usSpellPowerPerInt = sConfigMgr->GetOption<float>("ClasslessWildcard.UniversalStats.SpellPowerPerIntellect", 0.5f);

    cfg.statsEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.Stats.Enable", true);
    cfg.statStartingPoints = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Stats.StartingPoints", 4);
    cfg.statPointsPerLevel = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Stats.PointsPerLevel", 2);
    cfg.statValuePerPoint = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Stats.ValuePerPoint", 1);

    cfg.rebirthEnable = sConfigMgr->GetOption<bool>("ClasslessWildcard.Rebirth.Enable", true);
    cfg.rebirthCostGold = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.CostGold", 100);
    cfg.rebirthKillXpFirst = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.KillXpPctFirst", 100);
    cfg.rebirthKillXpPerRank = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.KillXpPctPerRank", 50);
    cfg.rebirthKillXpMax = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.KillXpPctMax", 300);
    cfg.rebirthOtherXpPerRank = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.OtherXpPctPerRank", 25);
    cfg.rebirthOtherXpMax = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.OtherXpPctMax", 100);
    cfg.rebirthStatPctPerRank = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.StatPctPerRank", 3);
    cfg.rebirthStatPctMax = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.StatPctMax", 15);
    cfg.rebirthLegacyAbilityEssence = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.LegacyAbilityEssence", 3);
    cfg.rebirthLegacyTalentEssence = sConfigMgr->GetOption<uint32>("ClasslessWildcard.Rebirth.LegacyTalentEssence", 2);

    cfg.npcEntry = sConfigMgr->GetOption<uint32>("ClasslessWildcard.NpcEntry", 990100);
}

// -------------------------------------------------------------------------
// Library building
// -------------------------------------------------------------------------

// Defined further down, beside BuildFormSpellMap, but needed here: the level
// re-gate has to know which forms only a talent can grant.
static void CW_FormsGrantedBy(uint32 spellId, std::vector<uint32>& out);

void ClasslessMgr::BuildLibrary()
{
    if (!cfg.enabled)
        return;

    _abilities.clear();
    _skillLearnedClassSpells.clear();
    _talents.clear();
    _spellToFirst.clear();

    // The low ranks under the Death Knight lines are attached to their line by
    // LoadLowRanks, and must never enter the pool as lines of their own: their
    // rows carry the Death Knight's skill line so the client files them in its
    // tab, and named like the stock line and longer than it, the name dedupe
    // below would keep the low chain and throw the stock one out.
    _lowRankSpells.clear();
    if (WorldDatabase.Query("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                            "AND TABLE_NAME = 'cw_ability_low_ranks'"))
        if (QueryResult low = WorldDatabase.Query("SELECT low_first_spell FROM cw_ability_low_ranks"))
            do
                for (uint32 sp = low->Fetch()[0].Get<uint32>(); sp; sp = sSpellMgr->GetNextSpellInChain(sp))
                    _lowRankSpells.insert(sp);
            while (low->NextRow());

    uint32 const dkMask = 1 << (CLASS_DEATH_KNIGHT - 1);

    // Which class does a skill line belong to?
    //
    // Blizzard stopped filling SkillLineAbility's ClassMask on rows added after
    // vanilla -- the skill line already says which class it is -- so every
    // ability from Burning Crusade and Wrath on a class line reads zero.
    // Skipping a zero mask therefore dropped twenty-eight real, trainer-taught
    // abilities out of the library with no trace: Penance, Starfall, Evocation,
    // Spellsteal, Riptide, Explosive Shot, Howling Blast, Scourge Strike,
    // Deterrence, Hex, Master's Call and the rest of that era.
    //
    // The line can answer for them. Collect the mask from the rows that DO name
    // a class and let the rest of the line inherit it. Pet and companion lines
    // have no such row anywhere, so they still resolve to zero and stay out,
    // which is what kept them out before.
    //
    // A MOUNT lends nothing, whatever mask its own row carries. SkillLine 777
    // is a class line by category and holds the paladin class mounts beside
    // every ordinary vendor mount, so the paladin bit used to inherit onto all
    // 311 mounts whose own ClassMask is 0. They then read as paladin abilities,
    // which put the Mounts line into _classSkillLines -- and a class line the
    // Hero has earned nothing in is dropped with SetSkill(line, 0, 0, 0), which
    // unlearns every spell on it. That is how a mount bought from a vendor
    // disappeared from character_spell on the next login.
    //
    // Stated as "a mount is nobody's class ability" rather than as the number
    // 777, and the two are the same thing here: against the client's own tables
    // this changes exactly one line's mask, 777 from 2 to 0.
    std::unordered_map<uint32, uint32> lineClassMask;
    for (uint32 i = 0; i < sSkillLineAbilityStore.GetNumRows(); ++i)
        if (SkillLineAbilityEntry const* sla = sSkillLineAbilityStore.LookupEntry(i))
            if (sla->ClassMask)
                if (SkillLineEntry const* line = sSkillLineStore.LookupEntry(sla->SkillLine))
                    if (line->categoryId == SKILL_CATEGORY_CLASS)
                    {
                        SpellInfo const* info = sSpellMgr->GetSpellInfo(sla->Spell);
                        if (info && info->HasAura(SPELL_AURA_MOUNTED))
                            continue;
                        lineClassMask[sla->SkillLine] |= sla->ClassMask;
                    }

    auto classMaskOf = [&lineClassMask](SkillLineAbilityEntry const* sla) -> uint32
    {
        if (sla->ClassMask)
            return sla->ClassMask;
        auto itr = lineClassMask.find(sla->SkillLine);
        return itr != lineClassMask.end() ? itr->second : 0u;
    };

    // The line can answer WHETHER a row belongs to a class. It cannot answer
    // WHICH class, and using it for that put abilities under the wrong heading.
    //
    // Acherus Deathcharger sits on two lines: Unholy, masked Death Knight, and
    // the shared Mounts line, masked nothing. The Mounts line's only masked
    // rows are the paladin Warhorse and Charger, so the fallback answered
    // "Paladin" and the Death Knight mount was filed under Paladin. Holy Light
    // went the same way: one of its thirteen ranks carries no mask, and Mass
    // Resurrection -- a priest spell -- shares the paladin Holy line, so that
    // one rank dragged Priest onto the whole chain.
    //
    // So: a spell that names its own class anywhere is attributed by that and
    // the line is not consulted. Only a spell that names a class NOWHERE falls
    // back to its line, which is the case the fallback exists for.
    std::unordered_map<uint32, uint32> spellRealMask;
    for (uint32 i = 0; i < sSkillLineAbilityStore.GetNumRows(); ++i)
        if (SkillLineAbilityEntry const* sla = sSkillLineAbilityStore.LookupEntry(i))
            if (sla->ClassMask)
                if (SkillLineEntry const* line = sSkillLineStore.LookupEntry(sla->SkillLine))
                    if (line->categoryId == SKILL_CATEGORY_CLASS)
                        spellRealMask[sla->Spell] |= sla->ClassMask;

    auto realMaskOf = [&spellRealMask](uint32 spellId) -> uint32
    {
        auto itr = spellRealMask.find(spellId);
        return itr != spellRealMask.end() ? itr->second : 0u;
    };

    // Per rank chain: what its rows actually claim, and what the line would say
    // if none of them claimed anything.
    std::unordered_map<uint32, uint32> entryRealMask;
    std::unordered_map<uint32, uint32> entryFallbackMask;

    // Trainer allowlist + REAL learn levels: what classes actually learn is
    // starter spells + class-trainer lists (npc_trainer). This kills NPC/pet
    // variants ("Demonic Immolate") and tiers every rank by the level a real
    // class would learn it.
    std::unordered_map<uint32, uint8> learnLevels; // spellId -> req level
    // Spells that reached learnLevels ONLY because another spell teaches them.
    // The dedupe below needs to tell those apart: see the comment there.
    std::unordered_set<uint32> taughtOnly;
    bool useTrainerFilter = cfg.trainerTaughtOnly;
    if (useTrainerFilter)
    {
        // AzerothCore master uses trainer/trainer_spell; older databases used
        // npc_trainer. A query against a missing table is FATAL, so probe
        // information_schema first and use whichever table this DB has.
        auto tableExists = [](char const* table) -> bool
        {
            QueryResult r = WorldDatabase.Query(
                "SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '{}'", table);
            return r != nullptr;
        };

        std::string trainerQuery;
        if (tableExists("trainer_spell"))
            trainerQuery = "SELECT SpellId, MIN(ReqLevel) FROM trainer_spell WHERE ReqSkillLine = 0 AND SpellId > 0 GROUP BY SpellId";
        else if (tableExists("npc_trainer"))
            trainerQuery = "SELECT SpellID, MIN(ReqLevel) FROM npc_trainer WHERE ReqSkillLine = 0 AND SpellID > 0 GROUP BY SpellID";

        if (trainerQuery.empty())
        {
            LOG_ERROR("module.classless", "mod-classless-wildcard: no trainer_spell/npc_trainer table found — "
                "TrainerTaughtOnly filter disabled for this session");
            useTrainerFilter = false;
        }

        if (useTrainerFilter)
        {
            if (QueryResult res = WorldDatabase.Query(trainerQuery))
            {
                do
                {
                    Field* f = res->Fetch();
                    uint32 sid = f[0].Get<uint32>();
                    uint8 lvl = uint8(std::min<uint32>(f[1].Get<uint32>(), 255));
                    SpellInfo const* si = sSpellMgr->GetSpellInfo(sid);
                    if (!si)
                        continue;
                    bool wrapper = false;
                    for (uint8 ei = 0; ei < MAX_SPELL_EFFECTS; ++ei)
                        if (si->Effects[ei].Effect == SPELL_EFFECT_LEARN_SPELL && si->Effects[ei].TriggerSpell)
                        {
                            learnLevels.emplace(uint32(si->Effects[ei].TriggerSpell), lvl);
                            wrapper = true;
                        }
                    if (!wrapper)
                        learnLevels.emplace(sid, lvl);
                } while (res->NextRow());
            }
            if (tableExists("playercreateinfo_spell_custom"))
                if (QueryResult res = WorldDatabase.Query("SELECT Spell FROM playercreateinfo_spell_custom"))
                    do
                        learnLevels.emplace(res->Fetch()[0].Get<uint32>(), uint8(1));
                    while (res->NextRow());

            // Trainers are not the only way a class gets a spell, and the two
            // gaps mattered: a spell learned automatically with the class
            // (every starting ability, and Battle Stance) and a spell handed
            // over by a class quest (Defensive Stance, Berserker Stance,
            // Taunt, Bear Form, Maul, the warlock's demons, the shaman's
            // totems). Neither is on a trainer list, so the filter dropped
            // every one of them -- which is why Rend could be rolled while
            // Battle Stance, the stance Rend cannot be used outside of, was
            // not in the library at all and could never be handed over.
            //
            // Both are read from the client's own data rather than a list of
            // ids, so they follow whatever a realm's DBCs actually say.
            uint32 autoLearned = 0, questTaught = 0;
            {
                std::unordered_set<uint32> classSpells;
                for (uint32 i = 0; i < sSkillLineAbilityStore.GetNumRows(); ++i)
                {
                    SkillLineAbilityEntry const* sla = sSkillLineAbilityStore.LookupEntry(i);
                    if (!sla || !classMaskOf(sla))
                        continue;
                    SkillLineEntry const* line = sSkillLineStore.LookupEntry(sla->SkillLine);
                    if (!line || line->categoryId != SKILL_CATEGORY_CLASS)
                        continue;
                    classSpells.insert(sla->Spell);

                    // AcquireMethod 1/2: learned with the skill line itself
                    if (sla->AcquireMethod != SKILL_LINE_ABILITY_LEARNED_ON_SKILL_VALUE
                        && sla->AcquireMethod != SKILL_LINE_ABILITY_LEARNED_ON_SKILL_LEARN)
                        continue;
                    SpellInfo const* si = sSpellMgr->GetSpellInfo(sla->Spell);
                    if (!si)
                        continue;
                    // hidden state and proc passives ride in the same way and
                    // are not abilities: they carry no level of their own
                    if (si->IsPassive())
                        continue;
                    uint32 lvl = si->SpellLevel ? si->SpellLevel : si->BaseLevel;
                    if (!lvl)
                        continue;
                    if (learnLevels.emplace(sla->Spell, uint8(std::min<uint32>(lvl, 255))).second)
                        ++autoLearned;
                }

                // Taught by another spell. Class quests reward a wrapper --
                // "Path of Defense", "Path of the Berserker", "Bear Form",
                // "Teach Summon Voidwalker" -- whose only effect is to teach
                // the real ability, so the ability itself appears on no list.
                for (uint32 sid = 1; sid < sSpellMgr->GetSpellInfoStoreSize(); ++sid)
                {
                    SpellInfo const* teacher = sSpellMgr->GetSpellInfo(sid);
                    if (!teacher)
                        continue;
                    // A TALENT that teaches a spell is not a quest: the spell
                    // is part of the talent and belongs to the talent tree.
                    // Admitting Primal Fury, Spirit Weapons and Tree of Life
                    // here would make each of them an ability line, which
                    // takes the talent off the tree, the ability stands in
                    // and strands everything that depends on it.
                    if (GetTalentSpellCost(sid))
                        continue;
                    for (uint8 ei = 0; ei < MAX_SPELL_EFFECTS; ++ei)
                    {
                        if (teacher->Effects[ei].Effect != SPELL_EFFECT_LEARN_SPELL)
                            continue;
                        uint32 taught = uint32(teacher->Effects[ei].TriggerSpell);
                        if (!taught || !classSpells.count(taught))
                            continue;
                        SpellInfo const* si = sSpellMgr->GetSpellInfo(taught);
                        if (!si)
                            continue;
                        uint32 lvl = si->SpellLevel ? si->SpellLevel : si->BaseLevel;
                        if (learnLevels.emplace(taught, uint8(std::min<uint32>(lvl ? lvl : 1, 255))).second)
                        {
                            taughtOnly.insert(taught);
                            ++questTaught;
                        }
                    }
                }
            }

            if (learnLevels.empty())
            {
                LOG_ERROR("module.classless", "mod-classless-wildcard: trainer tables yielded no class spells — "
                    "TrainerTaughtOnly filter disabled for this session");
                useTrainerFilter = false;
            }
            else
                LOG_INFO("module.classless", "mod-classless-wildcard: {} spells classes actually learn collected "
                         "({} learned with the class, {} from class quests)",
                         learnLevels.size(), autoLearned, questTaught);
        }
    }

    // ---- abilities from SkillLineAbility.dbc (class spells) ----
    std::vector<uint32> const taught = TaughtSpells();
    for (uint32 i = 0; i < sSkillLineAbilityStore.GetNumRows(); ++i)
    {
        SkillLineAbilityEntry const* sla = sSkillLineAbilityStore.LookupEntry(i);
        if (!sla || _lowRankSpells.count(sla->Spell))
            continue;
        uint32 const slaClassMask = classMaskOf(sla);
        if (!slaClassMask)
            continue;
        // Which class this row is FOR, as opposed to whether it belongs to one.
        uint32 const spellReal = realMaskOf(sla->Spell);
        uint32 const attribMask = spellReal ? spellReal : slaClassMask;
        if (!cfg.includeRacials && sla->RaceMask)
            continue;
        // Attribution, not admission: without it the Death Knight mount came in
        // through the Mounts line as a paladin spell even with IncludeDeathKnight off.
        if (!cfg.includeDeathKnight && (attribMask & dkMask) && attribMask == dkMask)
            continue;

        // only real class ability lines — keeps weapon/armor proficiencies,
        // professions, languages and generic junk out of the roll pool
        SkillLineEntry const* skillLine = sSkillLineStore.LookupEntry(sla->SkillLine);
        if (!skillLine || skillLine->categoryId != SKILL_CATEGORY_CLASS)
            continue;

        // Remember which tab the client will file this spell under. Done
        // before the pool filters below, so a spell kept out of the roll pool
        // still lands in the right tab if a Hero gets it some other way.
        _spellSkillLine[sla->Spell] = uint16(sla->SkillLine);
        _classSkillLines.insert(uint16(sla->SkillLine));

        SpellInfo const* info = sSpellMgr->GetSpellInfo(sla->Spell);

        // Spells the core hands out free with the line itself -- the ones a
        // Hero can end up with by owning nothing, and which StripUnearnedSpells
        // takes back: Holy Light, Seal of Righteousness, the rest of a
        // chassis's starter kit.
        //
        // VISIBLE ABILITIES ONLY. Seventeen of the rows here are passive or
        // hidden, and they are not free abilities at all -- they are the
        // machinery the core hangs off a skill line so that other spells work.
        // Rune Strike's proc enabler is one, and taking it away leaves Rune
        // Strike refusing to cast for the rest of the character's life; so are
        // Runic Focus, Forceful Deflection, Maelstrom Ready, Blood Plague,
        // Frost Fever, the judgement anti-dodge passive and ten more. The
        // sweep exists to take back free ABILITIES, and none of these is one.
        if (info && !info->IsPassive() && !info->HasAttribute(SPELL_ATTR0_DO_NOT_DISPLAY)
            && (sla->AcquireMethod == SKILL_LINE_ABILITY_LEARNED_ON_SKILL_VALUE
                || sla->AcquireMethod == SKILL_LINE_ABILITY_LEARNED_ON_SKILL_LEARN))
            _skillLearnedClassSpells.insert(sla->Spell);

        if (!info || !info->SpellName[0] || !*info->SpellName[0])
            continue;
        if (GetTalentSpellCost(sla->Spell)) // talent spells live in the talent pool
            continue;
        // A passive with a COOLDOWN is an ability wearing the wrong flag.
        // Reincarnation is the only one in the stock game: the self-res is
        // implemented as an always-on aura with a thirty-minute cooldown, so
        // the passive filter threw it out and Improved Reincarnation became a
        // talent that reduced the cooldown of a spell no Hero could own.
        if (info->IsPassive() && !cfg.includePassives
            && !info->RecoveryTime && !info->CategoryRecoveryTime)
            continue;
        // Spells the client will not draw in the spellbook, and that nothing
        // else lists either: the hidden halves of other spells (Light's Beacon,
        // Curse of Doom Effect, Pain Suppression's 44416) and the talent
        // effects that ride on an ability (Primal Fury, Fiery Payback, Fingers
        // of Frost, Tree of Life's 65139). Not one of them is something a Hero
        // could cast, see or spend Essence on.
        //
        // The ten Death Knight runes carry the same flag and are a different
        // case: they are RECIPES, listed in the runeforge window
        // rather than the spellbook, and castable only through Runeforging --
        // a trade skill, which the pool never stocks. A rolled rune would be a
        // card that does nothing. They are handed over with the skill instead,
        // free and on the trainer's own schedule: see GrantRuneforging.
        if (info->HasAttribute(SPELL_ATTR0_DO_NOT_DISPLAY))
            continue;
        if (cfg.excludedSpells.count(sla->Spell))
            continue;

        // proficiency-style and crafting effects never belong in the pool
        bool utility = false;
        for (uint8 ei = 0; ei < MAX_SPELL_EFFECTS && !utility; ++ei)
            switch (info->Effects[ei].Effect)
            {
                case SPELL_EFFECT_WEAPON:
                case SPELL_EFFECT_PROFICIENCY:
                case SPELL_EFFECT_DUAL_WIELD:
                case SPELL_EFFECT_LANGUAGE:
                case SPELL_EFFECT_TRADE_SKILL:
                case SPELL_EFFECT_SKILL:
                case SPELL_EFFECT_ATTACK:
                    utility = true;
                    break;
                default:
                    break;
            }
        if (utility)
            continue;

        // spells the module teaches for free: Auto Shot is the one on a class
        // line, and a free spell is never a card
        if (std::find(taught.begin(), taught.end(), sla->Spell) != taught.end())
            continue;

        uint32 first = sSpellMgr->GetFirstSpellInChain(sla->Spell);
        if (cfg.excludedSpells.count(first))
            continue;

        AbilityEntry& e = _abilities[first];
        if (!e.firstSpellId)
        {
            e.firstSpellId = first;
            e.passive = info->IsPassive();
        }
        entryRealMask[first] |= spellReal;
        entryFallbackMask[first] |= attribMask;
    }

    // A chain that names its own class anywhere is that class; only one that
    // names none anywhere takes the line's answer.
    for (auto& [first, e] : _abilities)
    {
        uint32 const real = entryRealMask[first];
        e.classMask = real ? real : entryFallbackMask[first];
    }

    // fill rank chains and heuristics
    for (auto itr = _abilities.begin(); itr != _abilities.end();)
    {
        AbilityEntry& e = itr->second;
        uint32 spellId = e.firstSpellId;
        while (spellId)
        {
            SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId);
            if (!info)
                break;
            e.ranks.push_back(spellId);
            e.rankLevels.push_back(uint8(info->SpellLevel ? info->SpellLevel : info->BaseLevel));
            _spellToFirst[spellId] = e.firstSpellId;
            spellId = sSpellMgr->GetNextSpellInChain(spellId);
        }

        if (e.ranks.empty())
        {
            itr = _abilities.erase(itr);
            continue;
        }

        // trainer filter: the line must contain at least one rank a class
        // actually learns; ranks take their REAL trainer learn level
        if (useTrainerFilter)
        {
            bool trainable = false;
            for (size_t ri = 0; ri < e.ranks.size(); ++ri)
                if (auto lvlItr = learnLevels.find(e.ranks[ri]); lvlItr != learnLevels.end())
                {
                    trainable = true;
                    if (lvlItr->second > e.rankLevels[ri])
                        e.rankLevels[ri] = lvlItr->second;
                }
            if (!trainable)
            {
                for (uint32 sp : e.ranks)
                    _spellToFirst.erase(sp);
                itr = _abilities.erase(itr);
                continue;
            }
            // learn levels never decrease across ranks
            for (size_t ri = 1; ri < e.rankLevels.size(); ++ri)
                if (e.rankLevels[ri] < e.rankLevels[ri - 1])
                    e.rankLevels[ri] = e.rankLevels[ri - 1];
        }

        SpellInfo const* firstInfo = sSpellMgr->GetSpellInfo(e.firstSpellId);
        if (firstInfo && firstInfo->SpellName[0])
            e.name = firstInfo->SpellName[0];
        e.type = ClassifyAbility(firstInfo, e.passive);

        // no talent row yet -- talents load later, and the re-gate pass below
        // rates every talent-taught line again once they have
        e.rarity = RarityFromPower(LineCooldown(e), 0, e.rankLevels.empty() ? 0 : e.rankLevels[0]);
        e.cost = cfg.abilityCostByRarity[uint8(e.rarity)];
        e.weight = 0; // 0 = use rarity weight
        ++itr;
    }

    // Dedupe by NAME: the DBC holds multiple spell ids with identical names
    // (unchained copies, NPC variants, Polymorph: Pig against Polymorph). Keep
    // the best line per name -- most ranks, then lowest id -- and take the rest
    // out of play, merging class masks so browsing still finds the survivor
    // under every class. A loser the module could still grant under the
    // surviving name is disabled; one that only ever came from a quest or an
    // item is dropped outright, so that source keeps working.
    //
    // Name alone is not enough to say two lines are the same ability. Blizzard
    // reused a few names for spells that do completely different things, and
    // merging those deletes one of them from the game: the Death Knight's
    // Death Coil, a level 55 nuke that also heals undead, was being thrown
    // away for the warlock's, a fear from level 42 that shares nothing but the
    // word. So the key is the name AND what the spell's first effect is. Every
    // pair that really is one ability under two ids still merges -- Track
    // Humanoids, Remove Curse, Seal of Righteousness and the two Shattrath
    // portals all match on that effect -- and a pair that only shares a name
    // now keeps both lines.
    {
        std::unordered_map<std::string, AbilityEntry*> byName;
        std::vector<uint32> dropped;
        uint32 disabled = 0;

        // name + "what it does", as the dedupe key
        auto identity = [](AbilityEntry const& a)
        {
            std::string key = a.name;
            if (SpellInfo const* info = sSpellMgr->GetSpellInfo(a.firstSpellId))
                for (uint8 ei = 0; ei < MAX_SPELL_EFFECTS; ++ei)
                    if (info->Effects[ei].Effect)
                    {
                        key += Acore::StringFormat("|{}|{}", uint32(info->Effects[ei].Effect),
                                                   uint32(info->Effects[ei].ApplyAuraName));
                        break;
                    }
            return key;
        };

        auto learnLevel = [](AbilityEntry const& a)
        {
            uint32 const lvl = a.rankLevels.empty() ? 0u : uint32(a.rankLevels[0]);
            return lvl ? lvl : 0xFFFFu;   // nothing teaches it: sorts last
        };
        auto betterThan = [&](AbilityEntry const& x, AbilityEntry const& y)
        {
            if (x.ranks.size() != y.ranks.size())
                return x.ranks.size() > y.ranks.size();
            if (learnLevel(x) != learnLevel(y))
                return learnLevel(x) < learnLevel(y);
            return x.firstSpellId < y.firstSpellId;
        };

        for (auto& [first, e] : _abilities)
        {
            if (!e.enabled || e.name.empty())
                continue;
            auto [itr2, inserted] = byName.try_emplace(identity(e), &e);
            if (inserted)
                continue;
            AbilityEntry* keep = itr2->second;

            // Which of two lines sharing a name is the real ability.
            //
            // Most ranks first, as it always was: a full chain is the ability,
            // and a single-rank copy of the same name is usually a piece of it.
            //
            // The tie-break used to be the lowest spell id, which is arbitrary
            // and kept the wrong half four times over. Track Humanoids kept the
            // DRUID's 5225 -- castable only in Cat Form, and not until level 32
            // -- over the hunter's 19883, which needs no form and arrives at
            // 10. The loser's class mask is merged into the winner just below,
            // so that Cat Form version was then listed under the HUNTER tab
            // as well, which is what players reported. Judgement of Light and
            // Judgement of Wisdom kept the debuff a judgement applies rather
            // than the judgement itself, and Death Grip kept the pull effect
            // rather than the spell that casts it.
            //
            // So the tie goes to the one a character learns EARLIER,
            // counting "no level at all" as last, and then to the lowest id so
            // the answer never depends on the order an unordered_map happens
            // to walk in. (Spells the spellbook will not draw at all never get
            // this far -- BuildLibrary drops them above.)
            bool const newBetter = betterThan(e, *keep);
            AbilityEntry* loser = newBetter ? keep : &e;
            if (newBetter)
            {
                e.classMask |= keep->classMask;
                itr2->second = &e;
            }
            else
                keep->classMask |= e.classMask;

            // A duplicate that is in the library ONLY because something teaches
            // it -- Polymorph: Pig, from its mage quest -- leaves the library
            // altogether rather than sitting here disabled. Disabled is the
            // worst of both: the Hero can never roll or buy it, AND
            // the outside-source block takes it back off them when the quest
            // hands it over, so the reward silently does nothing. Dropping the
            // line puts it back outside the module, where the quest teaches it
            // like it does on any realm. Lines that a trainer or the class
            // itself also teaches stay, disabled: those the module can grant
            // under their surviving name.
            bool taughtDuplicate = !loser->ranks.empty();
            for (uint32 rankSpell : loser->ranks)
                if (!taughtOnly.count(rankSpell))
                    taughtDuplicate = false;
            if (taughtDuplicate)
                dropped.push_back(loser->firstSpellId);
            else
            {
                loser->enabled = false;
                ++disabled;
            }
        }
        for (uint32 first : dropped)
        {
            if (auto itr2 = _abilities.find(first); itr2 != _abilities.end())
            {
                for (uint32 rankSpell : itr2->second.ranks)
                    _spellToFirst.erase(rankSpell);
                _abilities.erase(itr2);
            }
        }
        LOG_INFO("module.classless",
                 "mod-classless-wildcard: disabled {} duplicate-name ability lines, dropped {} taught-only duplicates",
                 disabled, uint32(dropped.size()));
    }

    // ---- talents from Talent.dbc / TalentTab.dbc ----
    for (uint32 i = 0; i < sTalentStore.GetNumRows(); ++i)
    {
        TalentEntry const* talent = sTalentStore.LookupEntry(i);
        if (!talent)
            continue;

        TalentTabEntry const* tab = sTalentTabStore.LookupEntry(talent->TalentTab);
        if (!tab || tab->petTalentMask || !tab->ClassMask)
            continue;
        if (!cfg.includeDeathKnight && tab->ClassMask == dkMask)
            continue;

        TalentPoolEntry t;
        t.talentId = talent->TalentID;
        t.tabId = talent->TalentTab;
        t.classMask = tab->ClassMask;
        t.row = talent->Row;
        t.col = talent->Col;
        // DependsOn is not read. A Hero takes any talent without the one
        // above it in the class tree: Flurry without Thundering Strikes.

        for (uint8 r = 0; r < MAX_TALENT_RANK; ++r)
        {
            uint32 rankSpell = talent->RankID[r];
            if (!rankSpell || !sSpellMgr->GetSpellInfo(rankSpell))
                break;
            if (cfg.excludedSpells.count(rankSpell))
                break;
            t.rankSpells[r] = rankSpell;
            t.maxRank = r + 1;
        }

        if (!t.maxRank)
            continue;

        t.rarity = RarityFromTalentRow(t.row);
        t.weight = 0;
        _talents[t.talentId] = t;
    }

    // Talent-granted spells lie about their level: Unstable Affliction reports
    // SpellLevel 6 although it is a 41-point talent, so level gating alone
    // would still hand it to a level 6 Hero. Gate them by the tree row that
    // actually grants them (row R unlocks at 10 + R*5). Runs before
    // LoadOverrides so an admin override still wins.
    {
        std::unordered_map<uint32, uint32> spellRow; // talent rank spell -> row
        for (auto const& [talentId, t] : _talents)
            for (uint8 r = 0; r < t.maxRank; ++r)
                if (t.rankSpells[r])
                    spellRow[t.rankSpells[r]] = t.row;

        // The same thing one step removed: a form only a TALENT grants, and the
        // tier that talent sits at. An ability castable only in such a form is
        // just as unreachable as the talent itself, however low its own level
        // reads -- Challenging Howl says level 1 and can only be used in
        // Metamorphosis, a 41-point Demonology talent, so it was turning up in
        // rolls fifty levels before anything could be done with it. Its two
        // siblings, Immolation Aura and Demon Charge, already read 60, which is
        // exactly what this gate computes.
        std::unordered_map<uint32, uint32> formRow;   // form -> the talent's row
        for (auto const& [talentId, t] : _talents)
            for (uint8 r = 0; r < t.maxRank; ++r)
            {
                if (!t.rankSpells[r])
                    continue;
                std::vector<uint32> forms;
                CW_FormsGrantedBy(t.rankSpells[r], forms);
                for (uint32 form : forms)
                {
                    uint32& have = formRow[form];
                    have = std::max(have, t.row);
                }
            }
        // and the forms an ABILITY can hand over, which need no gating at all
        std::unordered_set<uint32> abilityForms;
        for (auto const& [firstSpell, e] : _abilities)
            for (uint32 sp : e.ranks)
            {
                std::vector<uint32> forms;
                CW_FormsGrantedBy(sp, forms);
                abilityForms.insert(forms.begin(), forms.end());
            }

        uint32 regated = 0;
        for (auto& [firstSpell, e] : _abilities)
        {
            uint32 row = 0;
            bool fromTalent = false;
            for (uint32 sp : e.ranks)
                if (auto it = spellRow.find(sp); it != spellRow.end())
                {
                    fromTalent = true;
                    row = std::max(row, it->second);
                }
            // ...or every form it can be cast in comes from a talent. Only
            // then: a line that ALSO works in a form an ability grants is
            // reachable without the talent and is left alone.
            if (!fromTalent)
                if (SpellInfo const* info = sSpellMgr->GetSpellInfo(e.firstSpellId))
                    if (info->Stances
                        && !info->HasAttribute(SPELL_ATTR2_ALLOW_WHILE_NOT_SHAPESHIFTED))
                    {
                        bool fromAbilityForm = false;
                        for (uint32 form : abilityForms)
                            if (info->Stances & (uint64(1) << (form - 1)))
                                fromAbilityForm = true;
                        if (!fromAbilityForm)
                            for (auto const& [form, talentRow] : formRow)
                                if (info->Stances & (uint64(1) << (form - 1)))
                                {
                                    fromTalent = true;
                                    row = std::max(row, talentRow);
                                }
                    }

            if (!fromTalent || e.rankLevels.empty())
                continue;

            uint8 need = uint8(std::min<uint32>(255, 10 + row * 5));
            if (e.rankLevels[0] < need)
            {
                uint8 shift = need - e.rankLevels[0];
                for (uint8& lv : e.rankLevels)
                    lv = uint8(std::min<uint32>(255, uint32(lv) + shift));
                ++regated;
            }
            // The row is a rarity signal whether or not the level needed
            // moving: a capstone is a capstone at any level. This used to sit
            // behind the `continue` above, so a talent line already gated
            // correctly never had its row counted at all.
            e.rarity = RarityFromPower(LineCooldown(e), row, e.rankLevels[0]);
            e.cost = cfg.abilityCostByRarity[uint8(e.rarity)];
        }
        if (regated)
            LOG_INFO("module.classless",
                     "mod-classless-wildcard: re-gated {} talent-granted ability lines to their talent tier", regated);
    }

    // Variants come after the base pool is final (dedupe and talent re-gating
    // done) and before overrides, so a realm can still tune any variant row
    // in cw_ability_override like any other ability.
    LoadVariants();
    LoadForgedSpells();
    ResolveTalentAbilityLines();

    std::unordered_set<uint32> overridden;
    LoadOverrides(&overridden);
    // now the bases are final, and the variants can be told what they vary
    ResyncVariants(overridden);
    // after the variants and their rarity, before anything that walks ranks
    LoadLowRanks();
    SpreadDeathKnightLevels();
    BuildFormSpellMap();
    LoadFormKits();
    BuildClassPassives();
    LoadArchetypes();
    StripSpellTools();
    FreeTotemItems();
    GateOverpowerOnDodge();
    OpenRuneforging();
    PrepareNemesisTrack();
    PrepareSwearVendetta();
    LoadTalentReach();
    _libraryBuilt = true;

    LOG_INFO("module", "mod-classless-wildcard: library built — {} ability lines, {} talents.",
             _abilities.size(), _talents.size());
    LOG_INFO("module", CoreHasWandSchoolContext
        ? "mod-classless-wildcard: wand shots deal the wand's own damage school (core has CLASS_CONTEXT_WAND_SCHOOL)."
        : "mod-classless-wildcard: wand shots deal Physical damage: this core predates CLASS_CONTEXT_WAND_SCHOOL.");
}

void ClasslessMgr::LoadOverrides(std::unordered_set<uint32>* overridden)
{
    if (QueryResult result = WorldDatabase.Query("SELECT first_spell, rarity, cost, weight, enabled FROM cw_ability_override"))
    {
        do
        {
            Field* f = result->Fetch();
            if (overridden)
                overridden->insert(f[0].Get<uint32>());
            auto itr = _abilities.find(f[0].Get<uint32>());
            if (itr == _abilities.end())
                continue;
            AbilityEntry& e = itr->second;
            uint8 rarity = f[1].Get<uint8>();
            if (rarity < uint8(Rarity::Max))
                e.rarity = Rarity(rarity);
            if (uint32 cost = f[2].Get<uint32>())
                e.cost = cost;
            e.weight = f[3].Get<uint32>();
            e.enabled = f[4].Get<bool>();
        } while (result->NextRow());
    }

    if (QueryResult result = WorldDatabase.Query("SELECT talent_id, rarity, weight, enabled FROM cw_talent_override"))
    {
        do
        {
            Field* f = result->Fetch();
            auto itr = _talents.find(f[0].Get<uint32>());
            if (itr == _talents.end())
                continue;
            TalentPoolEntry& t = itr->second;
            uint8 rarity = f[1].Get<uint8>();
            if (rarity < uint8(Rarity::Max))
                t.rarity = Rarity(rarity);
            t.weight = f[2].Get<uint32>();
            t.enabled = f[3].Get<bool>();
        } while (result->NextRow());
    }
}

// A variant is registered one rarity tier above the line it varies, and that
// sum was worked out in LoadVariants -- which runs BEFORE LoadOverrides, on
// purpose, so a realm can tune a variant row in cw_ability_override like any
// other ability. The cost of that order is that every variant was derived from
// its base's heuristic rarity rather than its final one: the shipped example
// row makes Backstab epic, and its elemental copies stayed uncommon, one tier
// above the common Backstab used to be.
//
// So do the sum again now the bases are settled. A variant with a row of its
// own in cw_ability_override is left exactly as the realm wrote it.
uint32 ClasslessMgr::ResyncVariants(std::unordered_set<uint32> const& overridden)
{
    if (!cfg.elementalEnable)
        return 0;

    uint32 changed = 0;
    for (auto& [firstSpell, e] : _abilities)
    {
        if (!e.variant || !e.variantBase || overridden.count(firstSpell))
            continue;
        auto baseItr = _abilities.find(e.variantBase);
        if (baseItr == _abilities.end())
            continue;
        AbilityEntry const& base = baseItr->second;

        // a base switched off by an override takes its copies with it, the
        // same way LoadVariants refuses to build one from a disabled base
        if (!base.enabled && e.enabled)
        {
            e.enabled = false;
            ++changed;
        }

        uint8 const bumped = uint8(std::min<uint32>(uint32(base.rarity) + cfg.elementalRarityBump,
                                                    uint32(Rarity::Legendary)));
        if (uint8(e.rarity) == bumped)
            continue;

        e.rarity = static_cast<Rarity>(bumped);
        e.cost = cfg.abilityCostByRarity[bumped];
        e.weight = std::max<uint32>(1, cfg.wcRarityWeights[bumped] * cfg.elementalRollWeightPct / 100);
        ++changed;
    }

    if (changed)
        LOG_INFO("module.classless",
                 "mod-classless-wildcard: re-derived {} elemental variant(s) from their final base rarity", changed);
    return changed;
}

// Which ability puts a Hero into each shapeshift form?
//
// Derived from spell data rather than a table: a form spell is simply one whose
// aura is SPELL_AURA_MOD_SHAPESHIFT, and the form it grants is that effect's
// MiscValue. Only library entries are considered, so the map can never point at
// something a Hero has no way to obtain.
//
// EVERY rank is scanned, not just the first, and the map stores the rank spell
// that grants the form. Higher ranks change form: Dire Bear Form is rank 2 of
// Bear Form and puts you in form 8 rather than 5, and Swift Flight Form is rank
// 2 of Flight Form. Reading rank 1 alone left those two forms unmapped, so an
// ability locked to Dire Bear -- Mangle (Bear) -- could be rolled with no way
// to use it and nothing the module could hand over. Storing the rank rather
// than the line also keeps "can the Hero already use this?" honest: owning Bear
// Form at rank 1 is not owning Dire Bear.
// Which forms does this spell put you in? Usually its own MOD_SHAPESHIFT, but
// a talent often teaches the form instead of being it: the Tree of Life
// talent's rank spell is a LEARN_SPELL wrapper, and the shapeshift is on what
// it teaches. One level of that is followed, so the form is found either way --
// without it, form 2 belongs to nothing and a Hero holding Improved Tree of
// Life is told nothing at all.
//
// File scope because two passes need it: the form map, and the level re-gate
// that has to know which forms only a talent can grant.
static void CW_FormsGrantedBy(uint32 spellId, std::vector<uint32>& out)
{
    SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId);
    if (!info)
        return;
    for (uint8 ei = 0; ei < MAX_SPELL_EFFECTS; ++ei)
    {
        if (info->Effects[ei].ApplyAuraName == SPELL_AURA_MOD_SHAPESHIFT)
        {
            if (uint32 const form = uint32(info->Effects[ei].MiscValue))
                out.push_back(form);
            continue;
        }
        if (info->Effects[ei].Effect != SPELL_EFFECT_LEARN_SPELL || !info->Effects[ei].TriggerSpell)
            continue;
        SpellInfo const* taught = sSpellMgr->GetSpellInfo(uint32(info->Effects[ei].TriggerSpell));
        if (!taught)
            continue;
        for (uint8 tj = 0; tj < MAX_SPELL_EFFECTS; ++tj)
            if (taught->Effects[tj].ApplyAuraName == SPELL_AURA_MOD_SHAPESHIFT)
                if (uint32 const form = uint32(taught->Effects[tj].MiscValue))
                    out.push_back(form);
    }
}

void ClasslessMgr::BuildFormSpellMap()
{
    _formSpells.clear();
    for (auto const& [firstSpell, e] : _abilities)
        for (uint32 rankSpell : e.ranks)
        {
            std::vector<uint32> forms;
            CW_FormsGrantedBy(rankSpell, forms);
            for (uint32 form : forms)
                if (!_formSpells.count(form))
                    _formSpells[form] = rankSpell;
        }
    // And the forms that come from a TALENT rather than an ability. These
    // cannot be handed over -- Moonkin Form is a 31-point Balance talent, and
    // giving it away with Moonkin Aura would be a free talent for two Ability
    // Essence -- but knowing about them is the difference between telling the
    // Hero where the form comes from and silently handing them a spell that
    // will never fire.
    _formTalents.clear();
    for (auto const& [talentId, t] : _talents)
        for (uint32 rankSpell : t.rankSpells)
        {
            if (!rankSpell)
                continue;
            std::vector<uint32> forms;
            CW_FormsGrantedBy(rankSpell, forms);
            for (uint32 form : forms)
                if (!_formSpells.count(form) && !_formTalents.count(form))
                    _formTalents[form] = talentId;
        }
    LOG_INFO("module.classless", "mod-classless-wildcard: {} shapeshift forms mapped to abilities, "
             "{} more to talents", _formSpells.size(), _formTalents.size());
}

// An ability that can only be used in a stance or form is useless without it.
// Charge needs Battle Stance, Maul needs Bear Form, Shred needs Cat Form -- and
// under the class system nobody could ever hold one without the other, because
// the stance came with the class. A Hero can draw Charge on its own and find it
// permanently greyed out.
//
// SpellInfo::Stances is a mask of the forms a spell may be cast in, so this is
// general: it covers every stance- or form-locked ability in the game without
// naming any of them.
void ClasslessMgr::GrantRequiredForm(Player* player, AbilityEntry const& e, bool announce)
{
    GrantRequiredForm(player, e.firstSpellId, announce);
}

// A talent is locked to a form the same way, and nothing else covers it: it is
// not an ability line, so no grant path runs the rule above for it. Sweeping
// Strikes is castable only in Battle or Berserker Stance and Premeditation only
// from Stealth, and thirteen more talents only APPLY in a form -- Feral
// Swiftness does nothing outside Cat Form. Rank 1 carries the mask for the
// line, so testing it is testing the talent.
void ClasslessMgr::GrantTalentRequiredForm(Player* player, TalentPoolEntry const& t, bool announce)
{
    if (t.rankSpells[0])
        GrantRequiredForm(player, t.rankSpells[0], announce);
}

void ClasslessMgr::GrantRequiredForm(Player* player, uint32 spellId, bool announce)
{
    if (!cfg.formKitsEnable || _grantingKit)
        return;

    bool noAbility = false;
    uint32 const best = MissingFormSpell(spellId, [player](uint32 s) { return player->HasSpell(s); }, &noAbility);
    if (!best && !noAbility)
        return;
    SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId);
    if (!best)
    {
        // No ability grants any form this needs. Moonkin Aura is the one case
        // in the stock game: it needs Moonkin Form, which is a talent. Say so
        // once, when the ability arrives, rather than handing over a spell
        // that will never fire and explaining nothing.
        if (!announce || _revealSuppress)
            return;
        for (auto const& [form, talentId] : _formTalents)
        {
            if (!(info->Stances & (uint64(1) << (form - 1))))
                continue;
            if (GetState(player).talents.count(talentId))
                return;                       // they already have the talent
            auto t = _talents.find(talentId);
            if (t == _talents.end() || !t->second.rankSpells[0])
                return;
            Msg(player, Acore::StringFormat("{} can only be used in {}, which comes from a talent.",
                SpellName(spellId), SpellName(t->second.rankSpells[0])));
            return;
        }
        return;
    }

    // _formSpells stores the RANK that grants the form (Dire Bear Form, not
    // Bear Form), so resolve it back to the line that has to be owned.
    AbilityEntry const* formEntry = FindAbilityBySpell(best);
    if (!formEntry)
        return;
    // Already owned, just not at the rank that grants this form yet: the rank
    // arrives with level on its own. Re-granting here would rewrite the entry
    // and stamp a line the Hero BOUGHT as a free companion, which the prune
    // would then be entitled to take away.
    if (GetState(player).abilities.count(formEntry->firstSpellId))
        return;

    GrantGuard guard(_grantingKit);
    GrantAbilityInternal(player, *formEntry, GrantSource::Companion, true, false);
    if (!_revealSuppress)
        Msg(player, Acore::StringFormat("{} can only be used in {}, so that comes with it.",
            SpellName(spellId), SpellName(best)));
}

uint32 ClasslessMgr::MissingFormSpell(uint32 spellId, std::function<bool(uint32)> const& knows,
                                      bool* noAbility) const
{
    if (noAbility)
        *noAbility = false;
    SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId);
    if (!info || !info->Stances)
        return 0;

    // A non-empty Stances mask does NOT mean the spell needs a form. Half the
    // priest and druid book lists one -- Shadow Word: Pain names Shadowform,
    // Nature's Grasp names Cat, Bear and Moonkin -- and carries
    // SPELL_ATTR2_ALLOW_WHILE_NOT_SHAPESHIFTED, which is exactly what
    // SpellInfo::CheckShapeshift reads to allow the cast outside any form. The
    // mask is there to permit the form, not to require it, so handing one over
    // would be a free ability for an entry that needs nothing.
    if (info->HasAttribute(SPELL_ATTR2_ALLOW_WHILE_NOT_SHAPESHIFTED))
        return 0;

    // Stances is a 64-bit mask, so the bit has to be built as one: a 32-bit
    // shift is undefined past form 32 and quietly matches nothing.
    //
    // Already able to use it? Any one of the allowed forms is enough, so a
    // Hero who owns Berserker Stance is not handed Battle Stance as well.
    for (auto const& [form, formSpell] : _formSpells)
        if ((info->Stances & (uint64(1) << (form - 1))) && knows(formSpell))
            return 0;

    // Otherwise the lowest-numbered form that would unlock it, which keeps
    // the choice stable rather than depending on map order.
    uint32 best = 0, bestForm = 0;
    for (auto const& [form, formSpell] : _formSpells)
        if ((info->Stances & (uint64(1) << (form - 1))) && (!bestForm || form < bestForm))
        {
            bestForm = form;
            best = formSpell;
        }
    if (!best && noAbility)
        *noAbility = true;
    return best;
}

void ClasslessMgr::KitLines(std::vector<uint32> const& spells, std::vector<uint32>& out) const
{
    if (!cfg.formKitsEnable)
        return;
    for (uint32 rankSpell : spells)
        if (auto itr = _formKits.find(rankSpell); itr != _formKits.end())
            for (uint32 spellId : itr->second)
                if (AbilityEntry const* c = FindAbilityBySpell(spellId))
                    if (std::find(out.begin(), out.end(), c->firstSpellId) == out.end())
                        out.push_back(c->firstSpellId);
}

// Elemental variants: the same strike dealt as an element, generated into
// spell_dbc by data/sql/generators/gen_elemental_variants.py and listed in
// cw_ability_variants. Each row names the variant line's first spell and the
// base line it varies. The variant becomes an ordinary AbilityEntry -- bought,
// rolled, rerolled, locked, ranked up on level like anything else -- with its
// base's levels, class mask (so synergy counts it toward the same classes) and
// spellbook tab, and one rarity tier above the base because it is strictly
// the more interesting spell.
//
// A variant whose base is not in the pool is skipped and logged rather than
// registered: the generator mirrors BuildLibrary's filters, but a realm that
// excluded the base by config should not get the variant either.
// Spells that belong to no class, on the Hero skill line.
//
// These are generated rather than shipped by Blizzard: gen_forged_spells.py
// writes their Spell.dbc rows into spell_dbc and their line rows into
// skilllineability_dbc, and cw_forged_spells says which ones the module owns.
//
// They carry a class-masked SkillLineAbility row so the CLIENT files them under
// the Hero tab, which means the pass over SkillLineAbility.dbc sees them too and
// enters them like any trained ability. On a realm with TrainerTaughtOnly on,
// the trainer filter then throws them straight back out, because no trainer
// teaches them; with it off they survive, rated from their own power. Either
// way this table is the authority, so the id is taken back rather than shared,
// exactly as LoadVariants does for the elemental lines.
//
// Rarity is the one place forged spells differ from every other ability: their
// power was CHOSEN, not inherited, so a rarity in the row wins over the
// heuristic. 255 means "no opinion, rate it like anything else".
void ClasslessMgr::LoadForgedSpells()
{
    if (!cfg.forgedEnable)
        return;

    _forgedByRecipe.clear();
    QueryResult result = WorldDatabase.Query(
        "SELECT first_spell, recipe, rarity, type, reward FROM cw_forged_spells WHERE enabled = 1");
    if (!result)
    {
        LOG_INFO("module.classless", "mod-classless-wildcard: no forged spells configured");
        return;
    }

    GrantGuard guard(_applyingGrant);
    uint32 added = 0, skipped = 0;
    do
    {
        Field* f = result->Fetch();
        uint32 const firstSpell = f[0].Get<uint32>();
        std::string const recipe = f[1].Get<std::string>();
        uint8 const rarityRow = f[2].Get<uint8>();
        uint8 const typeRow = f[3].Get<uint8>();
        bool const reward = f[4].Get<uint8>() != 0;

        SpellInfo const* firstInfo = sSpellMgr->GetSpellInfo(firstSpell);
        if (!firstInfo)
        {
            LOG_WARN("module.classless",
                     "mod-classless-wildcard: forged spell {} ({}) is missing from spell_dbc; "
                     "run the module's SQL and restart", firstSpell, recipe);
            ++skipped;
            continue;
        }

        _abilities.erase(firstSpell);
        _forgedByRecipe[recipe] = firstSpell;

        AbilityEntry e;
        e.firstSpellId = firstSpell;
        e.passive = firstInfo->IsPassive();
        e.name = firstInfo->SpellName[0] ? firstInfo->SpellName[0] : recipe;
        // ClassifyAbility reads DmgClass, which these inherit from a donor, and
        // calls anything with a heal effect a Heal. Both are right for a class
        // spell and wrong here: Emberfeed is a nuke that feeds you, and Hurl is
        // a rock wearing Fireball's magic damage class. The row says how it is
        // FILED; DmgClass is left alone because it decides whether a hit can be
        // dodged or resisted, and the donor's value is the one known to work.
        e.type = typeRow <= uint8(AbilityType::Passive)
            ? static_cast<AbilityType>(typeRow)
            : ClassifyAbility(firstInfo, e.passive);
        e.forged = true;
        // A challenge-run reward is in the library so EndRun can hand it over,
        // and disabled for everything else: the roll pool, the essence shop
        // and the browser all read `enabled`, and GrantAbilityInternal does
        // not.
        e.enabled = !reward;
        // No class owns these, so every class can buy and roll them. The
        // browser reads the forged flag instead of the mask, or an all-classes
        // ability would be listed eleven times over.
        e.classMask = 0x5FF;

        for (uint32 sp = firstSpell; sp; sp = sSpellMgr->GetNextSpellInChain(sp))
        {
            SpellInfo const* info = sSpellMgr->GetSpellInfo(sp);
            if (!info)
                break;
            e.ranks.push_back(sp);
            uint32 const lvl = info->SpellLevel ? info->SpellLevel : info->BaseLevel;
            e.rankLevels.push_back(uint8(std::min<uint32>(lvl ? lvl : 1, 255)));
        }
        if (e.ranks.empty())
        {
            ++skipped;
            continue;
        }
        for (size_t ri = 1; ri < e.rankLevels.size(); ++ri)
            if (e.rankLevels[ri] < e.rankLevels[ri - 1])
                e.rankLevels[ri] = e.rankLevels[ri - 1];

        if (rarityRow <= uint8(Rarity::Legendary))
            e.rarity = static_cast<Rarity>(rarityRow);
        else
            e.rarity = RarityFromPower(LineCooldown(e), 0, e.rankLevels[0]);
        e.cost = cfg.abilityCostByRarity[uint8(e.rarity)];
        e.weight = 0;   // 0 = roll at the rarity's own weight

        for (uint32 sp : e.ranks)
            _spellToFirst[sp] = firstSpell;

        _abilities.emplace(firstSpell, std::move(e));
        ++added;
    } while (result->NextRow());

    // The generation id the rows were produced with. The client installer prints
    // the same id for the manifest it applied; when the two differ, a player's
    // tooltips describe rows this server is not running.
    std::string generation = "unknown";
    if (WorldDatabase.Query(
            "SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'cw_forged_meta'"))
        if (QueryResult gen = WorldDatabase.Query(
                "SELECT `value` FROM cw_forged_meta WHERE `key` = 'generation'"))
            generation = gen->Fetch()[0].Get<std::string>();

    LOG_INFO("module.classless",
             "mod-classless-wildcard: {} forged spell line(s) registered ({} skipped), generation {}",
             added, skipped, generation);
}

void ClasslessMgr::LoadVariants()
{
    if (!cfg.elementalEnable)
        return;

    QueryResult result = WorldDatabase.Query(
        "SELECT variant_first_spell, base_first_spell FROM cw_ability_variants WHERE enabled = 1");
    if (!result)
    {
        LOG_INFO("module.classless", "mod-classless-wildcard: no elemental variants configured");
        return;
    }

    uint32 added = 0, skipped = 0;
    do
    {
        Field* f = result->Fetch();
        uint32 const variantFirst = f[0].Get<uint32>();
        uint32 baseFirst = f[1].Get<uint32>();

        // The generator writes the first rank it copied. For a talent-taught
        // strike (Mortal Strike, Devastate, Mangle, Aimed Shot, Hemorrhage)
        // that is the first trained rank, not the talent spell that heads the
        // pool's line, so resolve through the rank map before the lookup.
        if (auto lineItr = _spellToFirst.find(baseFirst); lineItr != _spellToFirst.end())
            baseFirst = lineItr->second;

        auto baseItr = _abilities.find(baseFirst);
        if (baseItr == _abilities.end() || !baseItr->second.enabled)
        {
            // Expected for the Death Knight strikes on a realm with
            // IncludeDeathKnight off, so this is debug, not a warning; the
            // summary line below still carries the count.
            LOG_DEBUG("module.classless",
                      "mod-classless-wildcard: variant {} skipped, base {} is not in the ability pool",
                      variantFirst, baseFirst);
            ++skipped;
            continue;
        }
        if (variantFirst == baseFirst)
        {
            LOG_WARN("module.classless",
                     "mod-classless-wildcard: variant {} names itself as its own base, row ignored", variantFirst);
            ++skipped;
            continue;
        }

        // This table is the authority on what a variant id is. The pass over
        // SkillLineAbility.dbc enters every class-masked spell as an ordinary
        // ability, and a variant carries such a row so the client files it in
        // the right spellbook tab -- so a variant can already be sitting in
        // the pool, rated from its own power instead of one tier above its
        // base, and without the variant flag ResyncVariants needs to correct
        // it. Take the id back.
        _abilities.erase(variantFirst);

        AbilityEntry const& base = baseItr->second;
        AbilityEntry e;
        e.firstSpellId = variantFirst;
        e.passive = false;
        e.variant = true;

        // rank chain from spell_ranks, exactly as the stock pass walks it
        for (uint32 sp = variantFirst; sp; sp = sSpellMgr->GetNextSpellInChain(sp))
        {
            SpellInfo const* info = sSpellMgr->GetSpellInfo(sp);
            if (!info)
                break;
            e.ranks.push_back(sp);
            // the spell's own level, raised to the base rank's trainer level
            // where one exists, so a variant is never learnable before its base
            uint8 level = uint8(info->SpellLevel ? info->SpellLevel : info->BaseLevel);
            size_t const ri = e.ranks.size() - 1;
            if (ri < base.rankLevels.size())
                level = std::max(level, base.rankLevels[ri]);
            e.rankLevels.push_back(level);
        }
        if (e.ranks.empty())
        {
            LOG_WARN("module.classless",
                     "mod-classless-wildcard: variant {} skipped, spell is missing from spell_dbc", variantFirst);
            ++skipped;
            continue;
        }
        for (size_t ri = 1; ri < e.rankLevels.size(); ++ri)
            if (e.rankLevels[ri] < e.rankLevels[ri - 1])
                e.rankLevels[ri] = e.rankLevels[ri - 1];

        SpellInfo const* firstInfo = sSpellMgr->GetSpellInfo(variantFirst);
        if (firstInfo && firstInfo->SpellName[0])
            e.name = firstInfo->SpellName[0];
        e.type = ClassifyAbility(firstInfo, false);

        e.classMask = base.classMask;
        e.variantBase = baseFirst;
        uint8 const bumped = uint8(std::min<uint32>(uint32(base.rarity) + cfg.elementalRarityBump,
                                                    uint32(Rarity::Legendary)));
        e.rarity = static_cast<Rarity>(bumped);
        e.cost = cfg.abilityCostByRarity[bumped];
        // Roll weight is set explicitly rather than left to rarity. With the
        // shipped equal rarity weights the bump above changes nothing about
        // how often a variant rolls, and every strike gains seven siblings:
        // left at the rarity weight, the Wildcard pool would be mostly
        // elemental strikes. At 15% each, the seven together roughly equal one
        // more copy of the base.
        e.weight = std::max<uint32>(1, cfg.wcRarityWeights[bumped] * cfg.elementalRollWeightPct / 100);

        // same spellbook tab as the base
        if (auto lineItr = _spellSkillLine.find(base.firstSpellId); lineItr != _spellSkillLine.end())
            for (uint32 sp : e.ranks)
                _spellSkillLine[sp] = lineItr->second;
        for (uint32 sp : e.ranks)
            _spellToFirst[sp] = variantFirst;

        _abilities.emplace(variantFirst, std::move(e));
        ++added;
    } while (result->NextRow());

    // The generation id the rows were produced with. The client installer
    // prints the same id for the manifest it applied; when the two differ, a
    // player's tooltips describe rows this server is not running.
    std::string generation = "unknown";
    if (QueryResult meta = WorldDatabase.Query(
            "SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'cw_ability_variants_meta'"))
        if (QueryResult gen = WorldDatabase.Query(
                "SELECT `value` FROM cw_ability_variants_meta WHERE `key` = 'generation'"))
            generation = gen->Fetch()[0].Get<std::string>();

    LOG_INFO("module.classless",
             "mod-classless-wildcard: {} elemental variants registered ({} skipped), generation {}",
             added, skipped, generation);
}

// Every Death Knight ability starts at 55 with level-55 numbers. The ones whose
// numbers are tied to level get a chain of low ranks (10 to 50) below the stock
// ones, made by gen_low_ranks.py, and so do the elemental copies of the strikes.
// They go in front of the line's ranks here; firstSpellId stays the stock rank
// 1, which is what saved characters, archetypes and the addon name the line by.
// Run after the variants are loaded, since those are lines too.
void ClasslessMgr::LoadLowRanks()
{
    // DeathKnight.EarlyLevels, off by default. The low chains stay out of the
    // pool either way (_lowRankSpells); off, nothing teaches them.
    if (!cfg.dkEarlyLevels)
        return;
    if (!WorldDatabase.Query("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                             "AND TABLE_NAME = 'cw_ability_low_ranks'"))
        return;
    QueryResult result = WorldDatabase.Query("SELECT line_first_spell, low_first_spell FROM cw_ability_low_ranks");
    if (!result)
        return;

    uint32 lines = 0, skipped = 0;
    do
    {
        Field* f = result->Fetch();
        uint32 const lineFirst = f[0].Get<uint32>();
        uint32 const lowFirst = f[1].Get<uint32>();

        // Death Knight content off, or elemental variants off for a copy
        auto lineItr = _abilities.find(lineFirst);
        if (lineItr == _abilities.end() || lineItr->second.lowRanks || lineItr->second.rankLevels.empty())
        {
            ++skipped;
            continue;
        }
        AbilityEntry& e = lineItr->second;

        std::vector<uint32> low;
        std::vector<uint8> levels;
        for (uint32 sp = lowFirst; sp; sp = sSpellMgr->GetNextSpellInChain(sp))
        {
            SpellInfo const* info = sSpellMgr->GetSpellInfo(sp);
            if (!info)
                break;
            low.push_back(sp);
            levels.push_back(uint8(info->SpellLevel ? info->SpellLevel : info->BaseLevel));
        }
        if (low.empty() || low.size() > 255 || levels.back() > e.rankLevels.front())
        {
            LOG_WARN("module.classless",
                     "mod-classless-wildcard: low ranks {} skipped: missing from spell_dbc, or not below line {}",
                     lowFirst, lineFirst);
            ++skipped;
            continue;
        }

        e.ranks.insert(e.ranks.begin(), low.begin(), low.end());
        e.rankLevels.insert(e.rankLevels.begin(), levels.begin(), levels.end());
        e.lowRanks = uint8(low.size());
        // The line's own tab. SyncSpellbookTabs keeps a class skill line only
        // while something owned files under it, and removing a line unlearns
        // every spell on it (HAZARDS.md): a Hero holding only the low ranks
        // has to keep the stock line's tab. Horn of Winter's rows carry no
        // class mask, so the SkillLineAbility pass never filed them at all.
        auto tab = _spellSkillLine.find(lineFirst);
        uint16 const tabLine = tab != _spellSkillLine.end() ? tab->second : 0;
        for (uint32 sp : low)
        {
            _spellToFirst[sp] = lineFirst;
            if (tabLine)
                _spellSkillLine[sp] = tabLine;
        }
        ++lines;
    } while (result->NextRow());

    std::string generation = "unknown";
    if (WorldDatabase.Query("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                            "AND TABLE_NAME = 'cw_ability_low_ranks_meta'"))
        if (QueryResult gen = WorldDatabase.Query(
                "SELECT `value` FROM cw_ability_low_ranks_meta WHERE `key` = 'generation'"))
            generation = gen->Fetch()[0].Get<std::string>();

    LOG_INFO("module.classless",
             "mod-classless-wildcard: low ranks put under {} lines ({} skipped), generation {}",
             lines, skipped, generation);
}

void ClasslessMgr::SpreadDeathKnightLevels()
{
    _dkSpreadFrom = _dkSpreadTo = _dkSpreadCap = 0;
    uint8 lowStart = 0;
    for (auto const& [firstSpell, e] : _abilities)
        if (e.lowRanks)
            lowStart = lowStart ? std::min(lowStart, e.rankLevels.front()) : e.rankLevels.front();
    // without the low ranks loaded, the Death Knight's own levels stand
    if (!lowStart)
        return;

    uint32 const from = sWorld->getIntConfig(CONFIG_START_HEROIC_PLAYER_LEVEL);
    uint32 const cap = sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL);
    if (from <= lowStart || cap <= from)
        return;
    _dkSpreadFrom = from;
    _dkSpreadTo = lowStart;
    _dkSpreadCap = cap;

    uint32 const dkMask = 1u << (CLASS_DEATH_KNIGHT - 1);
    uint32 spread = 0;
    for (auto& [firstSpell, e] : _abilities)
    {
        if (e.lowRanks || e.classMask != dkMask)
            continue;
        // Acherus Deathcharger keeps 55: the class mounts come at 20, 40 and
        // 55 with the riding they need, and at 10 there is no riding at all
        if (SpellInfo const* info = sSpellMgr->GetSpellInfo(firstSpell); info && info->HasAura(SPELL_AURA_MOUNTED))
            continue;
        for (uint8& level : e.rankLevels)
            level = uint8(DeathKnightLevel(level));
        ++spread;
    }
    LOG_INFO("module.classless",
             "mod-classless-wildcard: {} Death Knight lines spread from levels {}-{} over {}-{}",
             spread, from, cap, uint32(lowStart), cap);
}

uint32 ClasslessMgr::DeathKnightLevel(uint32 level) const
{
    if (!_dkSpreadTo || level < _dkSpreadFrom)
        return level;
    return _dkSpreadTo + ((level - _dkSpreadFrom) * (_dkSpreadCap - _dkSpreadTo)
                          + (_dkSpreadCap - _dkSpreadFrom) / 2) / (_dkSpreadCap - _dkSpreadFrom);
}

void ClasslessMgr::OpenRuneforging()
{
    if (!cfg.dkEarlyLevels)
        return;
    uint32 opened = 0;
    for (uint32 i = 0; i < sSkillLineAbilityStore.GetNumRows(); ++i)
    {
        SkillLineAbilityEntry const* sla = sSkillLineAbilityStore.LookupEntry(i);
        if (!sla || sla->SkillLine != SKILL_RUNEFORGING)
            continue;
        SpellInfo const* info = sSpellMgr->GetSpellInfo(sla->Spell);
        if (!info || info->BaseLevel <= 1 || !info->HasEffect(SPELL_EFFECT_ENCHANT_ITEM))
            continue;
        const_cast<SpellInfo*>(info)->BaseLevel = 1;
        ++opened;
    }
    LOG_INFO("module.classless", "mod-classless-wildcard: {} rune spells take a weapon of any level", opened);
}

// A talent that teaches a spell (Pyroblast, Mortal Strike, Mangle) is, on a
// classless realm, just another door to an ability line the pool already
// carries: the trainer ranks of that same spell. Taking the talent grants the
// line outright, so the spell ranks up with level like anything bought or
// rolled instead of sitting at the talent's rank 1 for the rest of the
// character's life. Resolved once the pool is final: a talent rank spell that
// heads a line, or teaches one through a learn effect, names that line.
void ClasslessMgr::ResolveTalentAbilityLines()
{
    uint32 resolved = 0;
    for (auto& entry : _talents)
    {
        TalentPoolEntry& t = entry.second;   // a structured binding cannot be captured below
        t.abilityLines.clear();
        auto add = [&](uint32 spellId)
        {
            auto itr = _spellToFirst.find(spellId);
            if (itr == _spellToFirst.end())
                return;
            AbilityEntry const* e = GetAbility(itr->second);
            if (!e || !e->enabled)
                return;
            if (std::find(t.abilityLines.begin(), t.abilityLines.end(), e->firstSpellId) == t.abilityLines.end())
                t.abilityLines.push_back(e->firstSpellId);
        };
        for (uint8 r = 0; r < t.maxRank; ++r)
        {
            uint32 rankSpell = t.rankSpells[r];
            if (!rankSpell)
                continue;
            add(rankSpell);
            if (SpellInfo const* info = sSpellMgr->GetSpellInfo(rankSpell))
                for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
                    if (info->Effects[i].Effect == SPELL_EFFECT_LEARN_SPELL && info->Effects[i].TriggerSpell)
                        add(info->Effects[i].TriggerSpell);
        }
        if (!t.abilityLines.empty())
            ++resolved;
    }

    // Those talents leave the list altogether: the ability line is the one way
    // to the spell, and the entry is kept aside so a talent that depended on it
    // can be met by owning the ability instead.
    //
    // Not optional. Leaving them in place would put a spell like Mortal Strike
    // in the pool twice -- once as a talent that teaches it and once as a full
    // rank line -- at two different prices, with a prerequisite either one
    // could satisfy. That ambiguity is what this exists to remove.
    _replacedTalents.clear();
    for (auto itr = _talents.begin(); itr != _talents.end();)
    {
        if (itr->second.abilityLines.empty())
        {
            ++itr;
            continue;
        }
        _replacedTalents.emplace(itr->first, std::move(itr->second));
        itr = _talents.erase(itr);
    }
    LOG_INFO("module.classless",
             "mod-classless-wildcard: {} ability talents taken off the Talents list; their ability lines stand in for them ({} resolved)",
             _replacedTalents.size(), resolved);
}

// The spells that come free with a form or stance, from `cw_form_kits`. Both
// columns are plain spell ids so a realm can pair anything with anything; the
// shipped rows are the kits the class system itself hands out.
void ClasslessMgr::LoadFormKits()
{
    // Loaded whichever way the config is set: GrantFormKit checks the flag at
    // grant time, so a `.reload config` can turn the feature on and off without
    // a restart.
    _formKits.clear();
    QueryResult result = WorldDatabase.Query(
        "SELECT form_spell, granted_spell FROM cw_form_kits WHERE enabled = 1");
    if (!result)
    {
        LOG_INFO("module.classless", "mod-classless-wildcard: no form starter kits configured");
        return;
    }

    uint32 skipped = 0;
    do
    {
        Field* f = result->Fetch();
        uint32 formSpell = f[0].Get<uint32>();
        uint32 granted = f[1].Get<uint32>();

        // A row naming a spell this core does not have would silently grant
        // nothing, so say so rather than leaving it to be discovered in game.
        if (!sSpellMgr->GetSpellInfo(formSpell) || !sSpellMgr->GetSpellInfo(granted))
        {
            LOG_WARN("module.classless",
                     "mod-classless-wildcard: cw_form_kits row {} -> {} names a spell that does not exist, ignored",
                     formSpell, granted);
            ++skipped;
            continue;
        }

        std::vector<uint32>& kit = _formKits[formSpell];
        if (std::find(kit.begin(), kit.end(), granted) == kit.end())
            kit.push_back(granted);
    } while (result->NextRow());

    uint32 pairs = 0;
    for (auto const& entry : _formKits)
        pairs += uint32(entry.second.size());
    LOG_INFO("module.classless",
             "mod-classless-wildcard: {} form starter kits ({} spells{})",
             _formKits.size(), pairs,
             skipped ? Acore::StringFormat(", {} rows ignored", skipped) : std::string());
}

void ClasslessMgr::LoadArchetypes()
{
    _archetypes.clear();
    QueryResult result = WorldDatabase.Query("SELECT id, name, description, abilities, talents FROM cw_archetypes ORDER BY id");
    if (!result)
        return;

    do
    {
        Field* f = result->Fetch();
        Archetype arch;
        arch.id = f[0].Get<uint32>();
        arch.name = f[1].Get<std::string>();
        arch.description = f[2].Get<std::string>();

        std::string abilitiesCsv = f[3].Get<std::string>();
        std::string talentsCsv = f[4].Get<std::string>();

        // "id" or "id@level", see ParseAbilityEntry
        for (auto const& tok : Acore::Tokenize(abilitiesCsv, ',', false))
        {
            uint32 id = 0;
            uint8 wait = 0;
            if (ParseAbilityEntry(tok, id, wait) && _abilities.count(id))
                arch.AddAbility(id, wait);
        }

        // talents CSV: "talentId:rank,talentId:rank", each maybe "@level";
        // a bare "talentId" is rank 1
        for (auto const& tok : Acore::Tokenize(talentsCsv, ',', false))
        {
            uint32 tid = 0, rank = 1;
            uint8 wait = 0;
            if (!ParseTalentEntry(tok, tid, rank, wait))
            {
                Optional<uint32> bare = Acore::StringTo<uint32>(tok);
                if (!bare)
                    continue;
                tid = *bare;
            }
            if (_talents.count(tid))
                arch.AddTalent(tid, uint8(std::min<uint32>(rank, MAX_TALENT_RANK)), wait);
        }

        _archetypes[arch.id] = arch;
    } while (result->NextRow());

    LOG_INFO("module", "mod-classless-wildcard: loaded {} archetypes.", _archetypes.size());
}

std::string ClasslessMgr::SpellNameOf(uint32 spellId) const
{
    return SpellName(spellId);
}

std::string ClasslessMgr::ArchetypeName(uint32 archetypeId) const
{
    auto itr = _archetypes.find(archetypeId);
    return itr == _archetypes.end() ? std::string("an archetype") : itr->second.name;
}

std::string ClasslessMgr::ArchetypeName(CharState const& st) const
{
    if (st.archetype == CUSTOM_ARCHETYPE)
        return st.custom.name.empty() ? std::string("your own build") : st.custom.name;
    return ArchetypeName(st.archetype);
}

Archetype const* ClasslessMgr::FindArchetype(CharState const& st, uint32 id) const
{
    if (!id)
        return nullptr;
    if (id == CUSTOM_ARCHETYPE)
        return st.custom.id == CUSTOM_ARCHETYPE ? &st.custom : nullptr;
    auto itr = _archetypes.find(id);
    return itr == _archetypes.end() ? nullptr : &itr->second;
}

static std::string JoinNames(std::vector<std::string> const& names)
{
    std::string out;
    for (std::string const& n : names)
        out += (out.empty() ? "" : ", ") + n;
    return out;
}

bool ClasslessMgr::ApplyArchetype(Player* player, uint32 archetypeId, std::string* err)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Classless)
    {
        if (err) *err = "Archetypes are build templates for the Classless path.";
        return false;
    }

    if (!archetypeId)
    {
        if (!st.archetype)
        {
            if (err) *err = "You are not following an archetype.";
            return false;
        }
        std::string name = ArchetypeName(st);
        st.archetype = 0;
        SaveState(player);
        Msg(player, Acore::StringFormat("You no longer follow |cffffff00{}|r. Everything you own stays; from here you buy your own abilities and talents.", name));
        return true;
    }

    // The player's own build is followed through ApplyCustomArchetype, which
    // checks it first; this path takes the starter builds only.
    if (archetypeId == CUSTOM_ARCHETYPE || !_archetypes.count(archetypeId))
    {
        if (err) *err = "Unknown archetype.";
        return false;
    }
    return SwitchToArchetype(player, archetypeId, err);
}

bool ClasslessMgr::SwitchToArchetype(Player* player, uint32 archetypeId, std::string* err)
{
    CharState& st = GetState(player);

    // An archetype replaces the build. Abilities come off with a full refund,
    // exactly as unlearning them one by one would. Talents are only reset in
    // bulk, so a Hero who owns talents goes through a respec, which clears and
    // refunds every ability too. It costs nothing.
    if (!st.talents.empty())
    {
        std::string why;
        if (!Respec(player, &why))
        {
            if (err) *err = "Following a new archetype resets your talents. " + why;
            return false;
        }
    }
    else
    {
        std::vector<std::pair<uint32, GrantSource>> owned;
        // Heirlooms stay, as they do through a respec.
        for (auto const& [firstSpell, o] : st.abilities)
            if (o.source != GrantSource::Heirloom)
                owned.emplace_back(firstSpell, o.source);
        for (auto const& [firstSpell, source] : owned)
            if (AbilityEntry const* e = GetAbility(firstSpell))
            {
                RemoveAbilityInternal(player, *e);
                // Refund only what was BOUGHT. An ability that came with a
                // talent or free with another ability cost no essence, so
                // paying it back here minted it: buy Bear Form, take Maul and
                // Demoralizing Roar for free, then switch archetype and be
                // refunded for all three.
                if (source == GrantSource::Picked)
                    st.abilityEssence += AbilityCost(*e);
            }
    }

    st.archetype = archetypeId;
    SaveState(player);

    FollowResult got = FollowArchetype(player);
    std::string line = Acore::StringFormat("You now follow |cffffff00{}|r. Bought now: {} abilities, {} talent ranks.",
        ArchetypeName(st), got.abilities, got.talentRanks);
    auto queue = ArchetypeQueue(player);
    if (!queue.empty())
    {
        auto const& [firstSpell, unlock] = queue.front();
        if (unlock > player->GetLevel())
            line += Acore::StringFormat(" Next: {} at level {}.", SpellName(firstSpell), uint32(unlock));
        else
            line += Acore::StringFormat(" Next: {}, as soon as you have the Ability Essence.", SpellName(firstSpell));
    }
    Msg(player, line + Acore::StringFormat(" Ability Essence left: |cff00ff00{}|r, Talent Essence left: |cff00ff00{}|r.",
        st.abilityEssence, st.talentEssence));
    return true;
}

// ---- custom archetypes ------------------------------------------------------
namespace
{
    // A build's name as it may be shown and stored: printable characters only,
    // no '|' (the client's escape code) or field separators, trimmed, capped.
    std::string CleanBuildName(std::string const& in)
    {
        std::string out;
        for (char c : in)
        {
            unsigned char const u = static_cast<unsigned char>(c);
            if (u < 32 || c == '|' || c == ';' || c == ':' || c == ',' || c == '\t')
                continue;
            out += c;
        }
        size_t const b = out.find_first_not_of(' ');
        size_t const e = out.find_last_not_of(' ');
        out = b == std::string::npos ? std::string() : out.substr(b, e - b + 1);
        if (out.size() > CUSTOM_ARCHETYPE_NAME_MAX)
        {
            out.resize(CUSTOM_ARCHETYPE_NAME_MAX);
            // never leave half a UTF-8 character at the end
            while (!out.empty() && (static_cast<unsigned char>(out.back()) & 0xC0) == 0x80)
                out.pop_back();
            if (!out.empty() && (static_cast<unsigned char>(out.back()) & 0x80))
                out.pop_back();
        }
        return out;
    }
}

ClasslessMgr::PlanBudget ClasslessMgr::BudgetOf(Archetype const& arch) const
{
    PlanBudget b;
    uint8 const cap = uint8(std::min<uint32>(sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL), 255));
    b.totalA = cfg.startingAbilityEssence + LevelsEarned(cap, cfg.essenceStartLevel) * cfg.abilityEssencePerLevel;
    b.totalT = LevelsEarned(cap, cfg.talentEssenceStartLevel) * cfg.talentEssencePerLevel;
    // what comes free with another entry costs nothing, as in game
    std::set<uint32> freeLines;
    for (PlanStep const& s : PlanArchetype(arch, 0).abilities)
        if (s.free)
            freeLines.insert(s.spell);
    for (uint32 firstSpell : arch.abilities)
        if (AbilityEntry const* e = GetAbility(firstSpell))
            if (!freeLines.count(firstSpell))
                b.spentA += AbilityCost(*e);
    // each entry pays for the ranks it adds to what the build already has
    std::map<uint32, uint8> had;
    for (auto const& [talentId, rank] : arch.talents)
    {
        uint8& before = had[talentId];
        if (rank > before)
            b.spentT += cfg.talentFlatCost ? (before ? 0 : cfg.talentCostPerRank)
                                           : cfg.talentCostPerRank * uint32(rank - before);
        before = std::max(before, rank);
    }
    return b;
}

bool ClasslessMgr::ValidateCustomArchetype(Archetype& arch, std::string* err)
{
    auto fail = [err](std::string const& why) { if (err) *err = why; return false; };

    arch.name = CleanBuildName(arch.name);
    if (arch.name.empty())
        return fail("Give the build a name.");
    if (arch.abilities.empty() && arch.talents.empty())
        return fail("The build has nothing in it.");
    if (arch.abilities.size() > CUSTOM_ARCHETYPE_MAX || arch.talents.size() > CUSTOM_ARCHETYPE_MAX)
        return fail(Acore::StringFormat("A build can list at most {} abilities and {} talents.",
                                        CUSTOM_ARCHETYPE_MAX, CUSTOM_ARCHETYPE_MAX));

    // Abilities: each one a player could buy here, each once.
    std::set<uint32> seen;
    for (uint32 firstSpell : arch.abilities)
    {
        AbilityEntry const* e = GetAbility(firstSpell);
        if (!e || !e->enabled || (e->variant && !cfg.elementalInPool))
            return fail(Acore::StringFormat("{} cannot be bought on this realm.",
                        sSpellMgr->GetSpellInfo(firstSpell) ? SpellName(firstSpell) : std::string("An ability in the build")));
        if (!seen.insert(firstSpell).second)
            return fail(Acore::StringFormat("{} is in the build twice.", SpellName(firstSpell)));
    }

    // A level an entry is held back to has to be one a Hero can reach.
    uint32 const cap = sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL);
    for (size_t i = 0; i < arch.abilities.size(); ++i)
        if (arch.AbilityWait(i) > cap)
            return fail(Acore::StringFormat("{} is set for level {}, past the level cap of {}.",
                        SpellName(arch.abilities[i]), uint32(arch.AbilityWait(i)), cap));
    for (size_t i = 0; i < arch.talents.size(); ++i)
        if (arch.TalentWait(i) > cap)
            if (TalentPoolEntry const* t = GetTalent(arch.talents[i].first))
                return fail(Acore::StringFormat("{} is set for level {}, past the level cap of {}.",
                            SpellName(t->rankSpells[0]), uint32(arch.TalentWait(i)), cap));

    // Talents: each once, within its ranks, after whatever it needs.
    std::map<uint32, uint8> placed;   // talent -> rank, as the plan has it so far
    for (auto const& [talentId, rank] : arch.talents)
    {
        TalentPoolEntry const* t = GetTalent(talentId);
        if (!t || !t->enabled)
            return fail("A talent in the build is not on this realm.");
        std::string const name = SpellName(t->rankSpells[0]);
        if (!rank || rank > t->maxRank)
            return fail(Acore::StringFormat("{} has {} ranks, not {}.", name, uint32(t->maxRank), uint32(rank)));
        // A talent comes back once for each rank bought at a level of its
        // own: every time it appears, it is for a higher rank than before.
        if (auto prev = placed.find(talentId); prev != placed.end())
        {
            if (rank <= prev->second)
                return fail(Acore::StringFormat("{} rank {} is in the build twice.", name, uint32(rank)));
            placed[talentId] = rank;
            continue;
        }
        placed[talentId] = rank;
    }

    // The budget: the whole plan must be bought by the cap on a Hero with no
    // Rebirth bonus, so a build that is valid here is valid for anyone.
    PlanBudget const b = BudgetOf(arch);
    if (b.spentA > b.totalA)
        return fail(Acore::StringFormat("The build costs {} Ability Essence. A Hero earns {} by level {}.",
                    b.spentA, b.totalA, sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL)));
    if (b.spentT > b.totalT)
        return fail(Acore::StringFormat("The build costs {} Talent Essence. A Hero earns {} by level {}.",
                    b.spentT, b.totalT, sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL)));
    // Order can still leave a step unreached (an early ability waits for one
    // that unlocks late), so the simulation has the last word.
    ArchetypePlan const plan = PlanArchetype(arch, 0);
    for (PlanStep const& s : plan.abilities)
        if (!s.level)
            return fail(Acore::StringFormat("{} would never be bought in this order by level {}. Move it, or "
                        "what waits in front of it, earlier.", SpellName(s.spell), sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL)));
    for (PlanStep const& s : plan.talents)
        if (!s.level)
            return fail(Acore::StringFormat("{} would never be bought in this order by level {}.",
                        SpellName(s.spell), sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL)));
    // Each entry has a level of its own: the level it becomes available at,
    // or the later one the build holds it back to. The essence a Hero earns
    // has to cover it there, with everything set at or before it; a build
    // that only affords it later would buy it later than it says. Every
    // entry was checked above, so the plan's steps line up with the build's.
    for (size_t i = 0; i < plan.abilities.size() && i < arch.abilities.size(); ++i)
    {
        PlanStep const& s = plan.abilities[i];
        AbilityEntry const* e = GetAbility(arch.abilities[i]);
        uint8 const unlock = (cfg.respectLevelReqs && e && !e->rankLevels.empty()) ? e->rankLevels[0] : 1;
        uint8 const at = std::max<uint8>(unlock, arch.AbilityWait(i));
        if (!s.free && s.level > at)
            return fail(Acore::StringFormat("{} is set for level {}, but a Hero has the essence for it only at "
                        "level {}. Set it, or an entry before it, later.", SpellName(s.spell), uint32(at),
                        uint32(s.level)));
    }
    for (size_t i = 0; i < plan.talents.size() && i < arch.talents.size(); ++i)
    {
        PlanStep const& s = plan.talents[i];
        TalentPoolEntry const* t = GetTalent(arch.talents[i].first);
        uint8 const tier = (cfg.respectLevelReqs && t) ? uint8(10 + t->row * 5) : 1;
        uint8 const at = std::max<uint8>(tier, arch.TalentWait(i));
        if (s.level > at)
            return fail(Acore::StringFormat("{} is set for level {}, but a Hero has the essence for it only at "
                        "level {}. Set it, or an entry before it, later.", SpellName(s.spell), uint32(at),
                        uint32(s.level)));
    }
    return true;
}

std::vector<ClasslessMgr::RowProblem> ClasslessMgr::InspectCustomArchetype(Archetype const& arch) const
{
    std::vector<RowProblem> out;
    auto add = [&out](char kind, size_t index, char const* code, uint32 extra = 0)
    {
        RowProblem p;
        p.kind = kind;
        p.index = uint32(index);
        p.code = code;
        p.extra = extra;
        out.push_back(p);
    };

    std::set<uint32> seen;
    for (size_t i = 0; i < arch.abilities.size(); ++i)
    {
        uint32 const id = arch.abilities[i];
        AbilityEntry const* e = GetAbility(id);
        if (!e || !e->enabled || (e->variant && !cfg.elementalInPool))
            add('A', i, "gone");
        else if (!seen.insert(id).second)
            add('A', i, "twice");
    }

    std::map<uint32, uint8> placed;
    for (size_t i = 0; i < arch.talents.size(); ++i)
    {
        auto const& [talentId, rank] = arch.talents[i];
        TalentPoolEntry const* t = GetTalent(talentId);
        if (!t || !t->enabled)
        {
            add('T', i, "gone");
            continue;
        }
        if (auto prev = placed.find(talentId); prev != placed.end())
        {
            // a later rank of a talent already in the build is its own entry
            if (rank <= prev->second)
                add('T', i, "twice");
            else
                placed[talentId] = rank;
            continue;
        }
        if (!rank || rank > t->maxRank)
            add('T', i, "rank");
        placed[talentId] = rank;
    }

    // what the order leaves unbought by the cap, on a Hero with no Rebirth bonus
    ArchetypePlan const plan = PlanArchetype(arch, 0);
    std::map<uint32, size_t> abilityAt, talentAt;
    for (size_t i = 0; i < arch.abilities.size(); ++i)
        abilityAt.emplace(arch.abilities[i], i);
    for (size_t i = 0; i < arch.talents.size(); ++i)
        talentAt.emplace(arch.talents[i].first, i);
    for (PlanStep const& s : plan.abilities)
        if (!s.level)
            if (auto at = abilityAt.find(s.spell); at != abilityAt.end())
                add('A', at->second, "never");
    for (PlanStep const& s : plan.talents)
        if (!s.level)
            if (auto at = talentAt.find(s.talentId); at != talentAt.end())
                add('T', at->second, "never");
    return out;
}

void ClasslessMgr::SaveCustomArchetype(Player* player, Archetype const& arch)
{
    // see ParseAbilityEntry / ParseTalentEntry for the format
    std::string abilities, talents;
    for (size_t i = 0; i < arch.abilities.size(); ++i)
    {
        abilities += Acore::StringFormat("{}{}", abilities.empty() ? "" : ",", arch.abilities[i]);
        if (uint8 const wait = arch.AbilityWait(i))
            abilities += Acore::StringFormat("@{}", uint32(wait));
    }
    for (size_t i = 0; i < arch.talents.size(); ++i)
    {
        talents += Acore::StringFormat("{}{}:{}", talents.empty() ? "" : ",",
                                       arch.talents[i].first, uint32(arch.talents[i].second));
        if (uint8 const wait = arch.TalentWait(i))
            talents += Acore::StringFormat("@{}", uint32(wait));
    }
    std::string name = arch.name;
    CharacterDatabase.EscapeString(name);
    CharacterDatabase.Execute("REPLACE INTO cw_char_custom_archetype (guid, name, abilities, talents) VALUES ({}, '{}', '{}', '{}')",
        player->GetGUID().GetCounter(), name, abilities, talents);
}

bool ClasslessMgr::ApplyCustomArchetype(Player* player, Archetype arch, std::string* err)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Classless)
    {
        if (err) *err = "Archetypes are build templates for the Classless path.";
        return false;
    }
    if (!ValidateCustomArchetype(arch, err))
        return false;
    // Taken over before the switch: the refund and reset only look at what is
    // owned, and the message the switch prints names the new build.
    arch.id = CUSTOM_ARCHETYPE;
    std::string const was = st.archetype ? ArchetypeName(st) : std::string();
    st.custom = std::move(arch);
    SaveCustomArchetype(player, st.custom);
    if (!was.empty())
        st.archetype = 0;   // the respec inside the switch would otherwise name the new build as the one left
    return SwitchToArchetype(player, CUSTOM_ARCHETYPE, err);
}

Archetype ClasslessMgr::CurrentBuildAsArchetype(Player* player)
{
    Archetype out;
    CharState& st = GetState(player);
    std::vector<AbilityEntry const*> bought;
    for (auto const& [firstSpell, owned] : st.abilities)
        if (owned.source == GrantSource::Picked || owned.source == GrantSource::Rolled)
            if (AbilityEntry const* e = GetAbility(firstSpell))
                if (e->enabled)
                    bought.push_back(e);
    // bought as each unlocks: the order a follow would buy them in
    std::stable_sort(bought.begin(), bought.end(), [](AbilityEntry const* a, AbilityEntry const* b)
    {
        uint8 const la = a->rankLevels.empty() ? 1 : a->rankLevels[0];
        uint8 const lb = b->rankLevels.empty() ? 1 : b->rankLevels[0];
        return la != lb ? la < lb : a->firstSpellId < b->firstSpellId;
    });
    for (AbilityEntry const* e : bought)
        out.abilities.push_back(e->firstSpellId);

    // talents by tier, so every prerequisite comes before what needs it
    std::vector<std::pair<TalentPoolEntry const*, uint8>> talents;
    for (auto const& [talentId, rank] : st.talents)
        if (TalentPoolEntry const* t = GetTalent(talentId))
            if (t->enabled && rank)
                talents.emplace_back(t, rank);
    std::stable_sort(talents.begin(), talents.end(), [](auto const& a, auto const& b)
    {
        return a.first->row != b.first->row ? a.first->row < b.first->row : a.first->talentId < b.first->talentId;
    });
    for (auto const& [t, rank] : talents)
        out.talents.emplace_back(t->talentId, rank);
    return out;
}

uint32 ClasslessMgr::LevelsEarned(uint8 level, uint8 startLevel)
{
    return level >= startLevel ? uint32(level - startLevel + 1) : 0;
}

// The build's abilities are bought strictly in build order: the next one is
// taken as soon as it is unlocked and affordable, and nothing after it is
// touched before it. The cursor is the entry after the LAST owned one, so an
// ability the player unlearned on purpose further back is left alone.
size_t ClasslessMgr::ArchetypeCursor(CharState const& st, Archetype const& arch) const
{
    size_t cursor = 0;
    for (size_t i = 0; i < arch.abilities.size(); ++i)
        if (st.abilities.count(arch.abilities[i]))
            cursor = i + 1;
    return cursor;
}

ClasslessMgr::FollowResult ClasslessMgr::FollowArchetype(Player* player)
{
    FollowResult out;
    CharState& st = GetState(player);
    if (st.mode != Mode::Classless || !st.archetype)
        return out;
    Archetype const* found = FindArchetype(st, st.archetype);
    if (!found)
        return out;
    // a copy: buying can rewrite the state the custom build lives in
    Archetype const arch = *found;

    // Each purchase stays out of chat; the callers print one summary.
    GrantGuard quiet(_revealSuppress);

    uint8 level = player->GetLevel();
    for (size_t i = ArchetypeCursor(st, arch); i < arch.abilities.size(); ++i)
    {
        uint32 firstSpell = arch.abilities[i];
        if (st.abilities.count(firstSpell))
            continue;
        AbilityEntry const* e = GetAbility(firstSpell);
        if (!e || !e->enabled)
            continue;
        uint8 unlock = e->rankLevels.empty() ? 1 : e->rankLevels[0];
        if (cfg.respectLevelReqs && unlock > level)
            break;                                  // waits for the level
        if (arch.AbilityWait(i) > level)
            break;                                  // the build holds it for later
        if (!BuyAbility(player, firstSpell, nullptr))
        {
            out.stalled.push_back(SpellName(firstSpell));
            break;                                  // waits for essence
        }
        ++out.abilities;
        out.learned.push_back(SpellName(firstSpell));
    }

    // Talents strictly in plan order. The plan is written tier by tier, so
    // stopping at the first rank that cannot be bought yet keeps the tree
    // rules honest, and the next level-up carries on from that point.
    for (size_t i = 0; i < arch.talents.size(); ++i)
    {
        auto const& [talentId, rank] = arch.talents[i];
        uint8 owned = 0;
        if (auto o = st.talents.find(talentId); o != st.talents.end())
            owned = o->second;
        if (owned < rank && arch.TalentWait(i) > level)
            break;                                  // the build holds it for later
        bool blocked = false;
        while (owned < rank)
        {
            if (!BuyTalentRank(player, talentId, nullptr))
            {
                blocked = true;
                break;
            }
            ++owned;
            ++out.talentRanks;
        }
        if (blocked)
            break;
    }
    return out;
}

ClasslessMgr::ArchetypePlan ClasslessMgr::PlanArchetype(Player* player, uint32 archetypeId)
{
    CharState const* st = player ? FindState(player) : nullptr;
    Archetype const* arch = st ? FindArchetype(*st, archetypeId) : nullptr;
    if (!arch && archetypeId != CUSTOM_ARCHETYPE)
        if (auto itr = _archetypes.find(archetypeId); itr != _archetypes.end())
            arch = &itr->second;
    if (!arch)
        return ArchetypePlan();
    return PlanArchetype(*arch, st ? st->rebirths : 0);
}

ClasslessMgr::ArchetypePlan ClasslessMgr::PlanArchetype(Archetype const& arch, uint32 rebirths,
                                                       std::vector<uint32> const* heirlooms) const
{
    ArchetypePlan plan;
    plan.found = true;
    uint8 const cap = uint8(std::min<uint32>(sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL), 255));

    // every entry the follow would act on, in its order, level unknown yet
    std::vector<AbilityEntry const*> abilities;
    std::vector<uint8> waitA, waitT;      // the level each is held back to
    for (size_t i = 0; i < arch.abilities.size(); ++i)
        if (AbilityEntry const* e = GetAbility(arch.abilities[i]))
            if (e->enabled)
            {
                uint32 const firstSpell = arch.abilities[i];
                abilities.push_back(e);
                waitA.push_back(arch.AbilityWait(i));
                PlanStep step;
                step.spell = firstSpell;
                step.rarity = uint8(e->rarity);
                plan.abilities.push_back(step);
            }
    std::vector<TalentPoolEntry const*> talents;
    std::vector<uint8> want;
    std::map<uint32, uint8> ranksOf;   // talent -> ranks bought so far; one talent can be several entries
    std::vector<bool> started;
    for (size_t i = 0; i < arch.talents.size(); ++i)
        if (TalentPoolEntry const* t = GetTalent(arch.talents[i].first))
            if (t->enabled)
            {
                uint8 const target = std::min<uint8>(arch.talents[i].second, t->maxRank);
                if (!target)
                    continue;
                talents.push_back(t);
                waitT.push_back(arch.TalentWait(i));
                want.push_back(target);
                started.push_back(false);
                PlanStep step;
                step.spell = t->rankSpells[target - 1];
                step.rarity = uint8(t->rarity);
                step.talentId = t->talentId;
                step.rank = target;
                step.maxRank = t->maxRank;
                plan.talents.push_back(step);
            }

    // Every line the character holds, with the level it arrived at, bought
    // or free. FollowArchetype skips a line already owned and pays nothing
    // for it, so an entry that arrived with another is free here too.
    std::map<uint32, uint8> held;
    uint8 now = 1;
    // a spell is known once its line is held and its rank's level is reached
    // (rank 1 comes with the line), as GrantAbilityInternal teaches them
    auto knows = [&](uint32 spell) -> bool
    {
        auto f = _spellToFirst.find(spell);
        if (f == _spellToFirst.end() || !held.count(f->second))
            return false;
        AbilityEntry const* e = GetAbility(f->second);
        if (!e)
            return false;
        for (size_t i = 0; i < e->ranks.size(); ++i)
            if (e->ranks[i] == spell)
                return RankTaught(*e, i, now);
        return false;
    };
    // What lands for free, the way the grants do it: the kit, then the form
    // the spell needs. Those two come under the kit guard, so they bring
    // nothing further of their own.
    auto bringAlong = [&](std::vector<uint32> const& kitSpells, uint32 formFor)
    {
        std::vector<uint32> lines;
        KitLines(kitSpells, lines);
        for (uint32 line : lines)
            held.emplace(line, now);
        if (!cfg.formKitsEnable || !formFor)
            return;
        if (uint32 const formSpell = MissingFormSpell(formFor, knows))
            if (AbilityEntry const* form = FindAbilityBySpell(formSpell))
                held.emplace(form->firstSpellId, now);
    };
    // a line granted outright (bought, an heirloom, a talent's line)
    auto arrive = [&](AbilityEntry const& e)
    {
        held.emplace(e.firstSpellId, now);
        bringAlong(e.ranks, e.firstSpellId);
    };
    if (heirlooms)
        for (uint32 first : *heirlooms)
            if (AbilityEntry const* e = GetAbility(first))
                arrive(*e);

    uint32 spentA = 0, spentT = 0;
    size_t nextA = 0, nextT = 0;
    for (uint8 level = 1; level <= cap; ++level)
    {
        now = level;
        // what the essence schedule has paid by this level (see the rebuild
        // in the essence top-up), less what the plan has spent so far
        uint32 const earnedA = cfg.startingAbilityEssence
            + LevelsEarned(level, cfg.essenceStartLevel) * cfg.abilityEssencePerLevel
            + rebirths * cfg.rebirthLegacyAbilityEssence;
        uint32 const earnedT = LevelsEarned(level, cfg.talentEssenceStartLevel) * cfg.talentEssencePerLevel
            + rebirths * cfg.rebirthLegacyTalentEssence;

        // abilities strictly in order: one that waits holds up the rest, and
        // one already held is passed over at no cost
        while (nextA < abilities.size())
        {
            AbilityEntry const* e = abilities[nextA];
            if (auto h = held.find(e->firstSpellId); h != held.end())
            {
                plan.abilities[nextA].level = h->second;
                plan.abilities[nextA++].free = true;
                continue;
            }
            uint8 const unlock = e->rankLevels.empty() ? 1 : e->rankLevels[0];
            uint32 const cost = AbilityCost(*e);
            if ((cfg.respectLevelReqs && unlock > level) || waitA[nextA] > level || earnedA < spentA + cost)
                break;
            spentA += cost;
            plan.abilities[nextA++].level = level;
            arrive(*e);
        }

        // talent ranks in plan order, stopping at the first that cannot be
        // bought, the way FollowArchetype does
        while (nextT < talents.size())
        {
            TalentPoolEntry const* t = talents[nextT];
            uint8& owned = ranksOf[t->talentId];
            if (owned >= want[nextT])
            {
                ++nextT;
                continue;
            }
            uint32 const cost = (cfg.talentFlatCost && owned > 0) ? 0 : cfg.talentCostPerRank;
            if ((cfg.respectLevelReqs && level < 10 + t->row * 5) || waitT[nextT] > level
                || earnedT < spentT + cost)
                break;
            spentT += cost;
            if (!started[nextT])
            {
                started[nextT] = true;
                plan.talents[nextT].level = level;   // the level this entry's first rank is taken
            }
            if (!owned)
            {
                // what the first rank hands over, in GrantTalentRankInternal's
                // order: its ability lines, its kit, the form it needs
                for (uint32 first : t->abilityLines)
                    if (!held.count(first))
                        if (AbilityEntry const* e = GetAbility(first))
                            arrive(*e);
                std::vector<uint32> ranks;
                for (uint8 r = 0; r < t->maxRank && r < t->rankSpells.size(); ++r)
                    if (t->rankSpells[r])
                        ranks.push_back(t->rankSpells[r]);
                bringAlong(ranks, t->rankSpells[0]);
            }
            ++owned;
        }
    }
    return plan;
}

std::vector<std::pair<uint32, uint8>> ClasslessMgr::ArchetypeQueue(Player* player)
{
    std::vector<std::pair<uint32, uint8>> out;
    CharState& st = GetState(player);
    Archetype const* found = FindArchetype(st, st.archetype);
    if (!found)
        return out;
    Archetype const& arch = *found;
    for (size_t i = ArchetypeCursor(st, arch); i < arch.abilities.size(); ++i)
    {
        uint32 firstSpell = arch.abilities[i];
        if (st.abilities.count(firstSpell))
            continue;
        if (AbilityEntry const* e = GetAbility(firstSpell))
            out.emplace_back(firstSpell, std::max<uint8>(e->rankLevels.empty() ? uint8(1) : e->rankLevels[0],
                                                         arch.AbilityWait(i)));
    }
    return out;
}

// =========================================================================
// Rebirth: New Game Plus.
//
// A Hero at the cap starts over at level 1. The build is wiped except the
// heirlooms they name, the quest log is forgotten so every zone is new again
// (unless they choose to keep it), worn gear goes into the bags, and the character keeps what they EARNED:
// gold, bags, bank, reputation, riding and every flight path. Each Rebirth
// raises a rank that stacks for good -- XP rate, a stat percent, legacy
// essence, one more heirloom next time, and a title per rank.
// =========================================================================
namespace
{
    // Worn gear into the bags. A level-80 set on a level-1 body would make
    // the run a formality, and CanUseItem only runs at equip time, so the
    // core would have left it on. What the bags cannot hold goes by mail, the
    // same way the core returns a piece a character could no longer wear at
    // login, under the caller's subject and text. Returns how many pieces went
    // by mail, so the caller can say so.
    uint32 UnequipToBags(Player* player, std::vector<uint8> const& slots,
                         std::string const& subject, std::string const& body)
    {
        uint32 mailed = 0;
        for (uint8 slot : slots)
        {
            Item* item = player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
            if (!item)
                continue;
            ItemPosCountVec dest;
            if (player->CanStoreItem(NULL_BAG, NULL_SLOT, dest, item, false) == EQUIP_ERR_OK)
            {
                player->RemoveItem(INVENTORY_SLOT_BAG_0, slot, true);
                player->StoreItem(dest, item, true);
                continue;
            }
            player->MoveItemFromInventory(INVENTORY_SLOT_BAG_0, slot, true);
            CharacterDatabaseTransaction trans = CharacterDatabase.BeginTransaction();
            item->DeleteFromInventoryDB(trans);
            item->SaveToDB(trans);
            MailDraft(subject, body)
                .AddItem(item)
                .SendMailTo(trans, player, MailSender(player, MAIL_STATIONERY_GM), MAIL_CHECK_MASK_COPIED);
            CharacterDatabase.CommitTransaction(trans);
            ++mailed;
        }
        return mailed;
    }

    uint32 UnequipAllToBags(Player* player)
    {
        std::vector<uint8> slots;
        for (uint8 slot = EQUIPMENT_SLOT_START; slot < EQUIPMENT_SLOT_END; ++slot)
            slots.push_back(slot);
        return UnequipToBags(player, slots, "Rebirth",
            "Your bags were full when you were reborn. This was on your back.");
    }

    // What a caller adds to its own message when gear did not fit.
    std::string MailedNotice(uint32 mailed)
    {
        if (!mailed)
            return "";
        return Acore::StringFormat(" Your bags were full, so {} piece{} of gear {} mailed to you.",
                                   mailed, mailed == 1 ? "" : "s", mailed == 1 ? "was" : "were");
    }

    // The quest log forgotten: everything in progress dropped, everything
    // ever turned in unmarked, the map unexplored. This is what gives a
    // second run its XP -- a Hero who has done every quest once has no
    // quests left, and kills alone would make 1 to 80 a grind. A player who
    // would rather not redo them keeps the lot, and the map with it.
    void ForgetQuests(Player* player)
    {
        for (uint16 slot = 0; slot < MAX_QUEST_LOG_SIZE; ++slot)
            if (uint32 questId = player->GetQuestSlotQuestId(slot))
            {
                player->RemoveActiveQuest(questId, false);
                player->SetQuestSlot(slot, 0);
            }
        // a copy: each removal edits the set being walked
        RewardedQuestSet const rewarded = player->getRewardedQuests();
        for (uint32 questId : rewarded)
            player->RemoveRewardedQuest(questId, false);
        player->ResetDailyQuestStatus();
        player->ResetWeeklyQuestStatus();
        player->ResetMonthlyQuestStatus();
        for (uint16 i = 0; i < PLAYER_EXPLORED_ZONES_SIZE; ++i)
            player->SetUInt32Value(PLAYER_EXPLORED_ZONES_1 + i, 0);
        // The "!" over every quest giver is not pushed from here: the client
        // asks for the lot again when it loads a map, and Rebirth ends with
        // the teleport to the starting area.
    }
}

uint32 ClasslessMgr::RebirthCost(CharState const& st) const
{
    return cfg.rebirthCostGold * (st.rebirths + 1);
}

uint32 ClasslessMgr::MaxHeirlooms(CharState const& st) const
{
    return st.rebirths + 1;
}

bool ClasslessMgr::RebirthEligible(Player* player) const
{
    return player && player->GetLevel() >= sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL);
}

uint32 ClasslessMgr::RebirthXpPct(Player* player, bool kill) const
{
    if (!player)
        return 0;
    CharState const& st = const_cast<ClasslessMgr*>(this)->GetState(player);
    if (st.exempt || !st.rebirths)
        return 0;
    if (kill)
        return std::min(cfg.rebirthKillXpFirst + cfg.rebirthKillXpPerRank * (st.rebirths - 1),
                        cfg.rebirthKillXpMax);
    return std::min(cfg.rebirthOtherXpPerRank * st.rebirths, cfg.rebirthOtherXpMax);
}

// The rank on the buff bar: "Reborn", gen_forged_spells.py's REBIRTH_AURA_ID,
// with the rank as its stack count. A display only -- the bonuses below and
// in RebirthXpPct do the work, so a lost aura costs nothing but the icon --
// and the addon writes its hover text from the rank and the realm's numbers.
// test_forged.py refuses a build where this id and the generator's disagree.
static constexpr uint32 REBIRTH_AURA = 962047;

void ClasslessMgr::SyncRebirthAura(Player* player, uint32 rank)
{
    if (!rank)
    {
        player->RemoveAurasDueToSpell(REBIRTH_AURA);
        return;
    }
    if (!sSpellMgr->GetSpellInfo(REBIRTH_AURA))
        return;
    Aura* aura = player->GetAura(REBIRTH_AURA);
    if (!aura)
        aura = player->AddAura(REBIRTH_AURA, player);
    if (aura && aura->GetStackAmount() != rank)
        aura->SetStackAmount(uint8(std::min<uint32>(rank, 255)));
}

// Armor weight. Every Hero may wear any armor, so each weight carries its own
// trade: an aura per weight (gen_forged_spells.py ARMOR_WEIGHTS). Plate and
// mail slow casting a lot and attacks a little; leather slows casting a little
// and quickens attacks and dodging; cloth sharpens spells and mana. Every
// effect holds the FULL-SET value, which the tooltip quotes; this scales each
// by how many of the eight armor slots carry that weight, and takes the aura
// away when none do. Never cancelled and kept through death; the 2-second
// tick puts back anything that removes it anyway.
namespace
{
    // The conf key for each effect, in the row's order: ArmorWeight.<key>.
    struct ArmorWeight { uint32 subclass; uint32 aura; std::array<char const*, MAX_SPELL_EFFECTS> keys; };
    constexpr ArmorWeight ARMOR_WEIGHTS[] = {
        { ITEM_SUBCLASS_ARMOR_PLATE,   962043, { "Plate.CastSpeed", "Plate.AttackSpeed", nullptr } },
        { ITEM_SUBCLASS_ARMOR_MAIL,    962044, { "Mail.CastSpeed", "Mail.AttackSpeed", nullptr } },
        { ITEM_SUBCLASS_ARMOR_LEATHER, 962045, { "Leather.CastSpeed", "Leather.AttackSpeed", "Leather.Dodge" } },
        { ITEM_SUBCLASS_ARMOR_CLOTH,   962046, { "Cloth.SpellCrit", "Cloth.ManaRegen", nullptr } },
    };
    // Beyond this a value is a typo, not a choice: a speed past +-100% stops a
    // swing or a cast altogether.
    constexpr int32 ARMOR_WEIGHT_VALUE_LIMIT = 100;
    // The four above are hidden; this one "Armor" aura is what the buff bar
    // shows, there while any of them is, and the addon writes its hover text
    // from the AW report.
    constexpr uint32 ARMOR_DISPLAY_AURA = 962042;
    // the slots armor weight counts: the cloak is cloth for everyone, and
    // shirts and tabards weigh nothing
    constexpr uint8 ARMOR_SLOTS[] = {
        EQUIPMENT_SLOT_HEAD, EQUIPMENT_SLOT_SHOULDERS, EQUIPMENT_SLOT_CHEST, EQUIPMENT_SLOT_WAIST,
        EQUIPMENT_SLOT_LEGS, EQUIPMENT_SLOT_FEET, EQUIPMENT_SLOT_WRISTS, EQUIPMENT_SLOT_HANDS,
    };
}

static void LoadArmorWeightValues(Config& cfg)
{
    cfg.armorWeightValues.clear();
    for (ArmorWeight const& w : ARMOR_WEIGHTS)
        for (char const* key : w.keys)
        {
            if (!key)
                continue;
            std::string const name = std::string("ClasslessWildcard.ArmorWeight.") + key;
            std::string const text = sConfigMgr->GetOption<std::string>(name, "", false);
            if (text.empty())
                continue;   // the spell row decides
            Optional<int32> value = Acore::StringTo<int32>(text);
            if (!value || std::abs(*value) > ARMOR_WEIGHT_VALUE_LIMIT)
            {
                LOG_ERROR("module.classless", "mod-classless-wildcard: {} = \"{}\" is not a whole number from {} to {}; "
                          "using the spell's own value", name, text, -ARMOR_WEIGHT_VALUE_LIMIT, ARMOR_WEIGHT_VALUE_LIMIT);
                continue;
            }
            cfg.armorWeightValues[key] = *value;
        }
}

void ClasslessMgr::SyncArmorWeight(Player* player, bool push)
{
    CharState* st = FindState(player);
    // Off in the conf: nobody carries it, so the next tick takes the auras
    // away, after a .reload config as well as at startup.
    bool const hero = cfg.armorWeight && st && !st->exempt;

    std::map<uint32, int32> worn;   // armor subclass -> pieces
    if (hero)
        for (uint8 slot : ARMOR_SLOTS)
            if (Item* item = player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
                if (ItemTemplate const* proto = item->GetTemplate())
                    if (proto->Class == ITEM_CLASS_ARMOR)
                        ++worn[proto->SubClass];

    // "AW|aura:pieces:in force,...:full set,...;" for every weight, the
    // amounts exactly as applied, so the addon's hover text shows what the
    // pieces worn really give rather than only the full-set numbers
    std::string report = "AW|";
    bool anyWorn = false;
    for (ArmorWeight const& w : ARMOR_WEIGHTS)
    {
        SpellInfo const* info = sSpellMgr->GetSpellInfo(w.aura);
        if (!info)
            continue;   // the world SQL is older than this build

        // each effect's share of its full-set value, for the pieces worn
        std::array<int32, MAX_SPELL_EFFECTS> amount = {};
        bool any = false;
        std::string now, full;
        for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
            if (info->Effects[i].IsAura())
            {
                // the conf's value when it sets one, else the row's
                int32 fullSet = info->Effects[i].CalcValue();
                if (w.keys[i])
                {
                    auto set = cfg.armorWeightValues.find(w.keys[i]);
                    if (set != cfg.armorWeightValues.end())
                        fullSet = set->second;
                }
                amount[i] = fullSet * worn[w.subclass] / int32(std::size(ARMOR_SLOTS));
                any = any || amount[i] != 0;
                now += Acore::StringFormat("{}{}", now.empty() ? "" : ",", amount[i]);
                full += Acore::StringFormat("{}{}", full.empty() ? "" : ",", fullSet);
            }
        report += Acore::StringFormat("{}:{}:{}:{};", w.aura, worn[w.subclass], now, full);
        if (!any)
        {
            player->RemoveAurasDueToSpell(w.aura);
            continue;
        }
        anyWorn = true;
        Aura* aura = player->GetAura(w.aura);
        if (!aura)
            aura = player->AddAura(w.aura, player);
        if (!aura)
            continue;
        for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
            if (AuraEffect* eff = aura->GetEffect(i))
            {
                // the amount is the pieces worn, not the row's value: nothing
                // else may recalculate it back
                eff->SetCanBeRecalculated(false);
                if (eff->GetAmount() != amount[i])
                    eff->ChangeAmount(amount[i]);
            }
    }

    if (!anyWorn)
        player->RemoveAurasDueToSpell(ARMOR_DISPLAY_AURA);
    else if (!player->HasAura(ARMOR_DISPLAY_AURA) && sSpellMgr->GetSpellInfo(ARMOR_DISPLAY_AURA))
        player->AddAura(ARMOR_DISPLAY_AURA, player);

    if (st && (push || st->armorWeightSent != report))
    {
        st->armorWeightSent = report;
        PushAddon(player, report);
    }
}

// The rank's stat percent, as a modifier on the five primary stats -- not an
// aura, which a player could right-click off and which a cinematic or a
// death could drop. Reapplied at login and after every Rebirth.
void ClasslessMgr::ApplyRebirthMods(Player* player)
{
    CharState& st = GetState(player);
    SyncRebirthAura(player, st.exempt ? 0 : st.rebirths);
    int32 const want = st.exempt ? 0
        : int32(std::min(cfg.rebirthStatPctPerRank * st.rebirths, cfg.rebirthStatPctMax));
    if (want == st.appliedRebirthPct)
        return;
    for (uint8 i = 0; i < MAX_STATS; ++i)
    {
        UnitMods const mod = UnitMods(UNIT_MOD_STAT_START + i);
        // ApplyStatPctModifier MULTIPLIES, so taking a percent off again is
        // the inverse factor, not the negative: x * (1 + p) * (1 + q) == x.
        if (st.appliedRebirthPct)
            player->ApplyStatPctModifier(mod, TOTAL_PCT,
                -100.0f * float(st.appliedRebirthPct) / (100.0f + float(st.appliedRebirthPct)));
        if (want)
            player->ApplyStatPctModifier(mod, TOTAL_PCT, float(want));
    }
    st.appliedRebirthPct = want;
}

// One title per rank, in order. The module's own: gen_forged_spells.py's
// TITLES, which the forged SQL writes to chartitles_dbc for this server and
// the client patch appends to CharTitles.dbc. The ids here are that list's,
// and test_forged.py refuses a build where the two disagree. Returns the
// last title granted just now, 0 if none was new.
uint32 ClasslessMgr::GrantRebirthTitles(Player* player)
{
    static constexpr uint32 TITLES[] = {
        180,    // the Reborn
        181,    // the Twice Reborn
        182,    // the Thrice Reborn
        183,    // the Many-Lived
        184,    // the Eternal
    };
    CharState& st = GetState(player);
    if (st.exempt)
        return 0;
    uint32 granted = 0;
    for (uint32 i = 0; i < st.rebirths && i < std::size(TITLES); ++i)
        if (CharTitlesEntry const* title = sCharTitlesStore.LookupEntry(TITLES[i]))
            if (!player->HasTitle(title))
            {
                player->SetTitle(title);
                granted = TITLES[i];
            }
    return granted;
}

bool ClasslessMgr::Rebirth(Player* player, std::vector<uint32> const& heirlooms, bool keepQuests, std::string* err)
{
    CharState& st = GetState(player);
    if (!cfg.rebirthEnable)
    {
        if (err) *err = "Rebirth is disabled on this realm.";
        return false;
    }
    if (st.exempt)
    {
        if (err) *err = "This character does not walk the Hero's path.";
        return false;
    }
    if (st.mode != Mode::Classless && st.mode != Mode::Wildcard)
    {
        if (err) *err = "Choose your path first.";
        return false;
    }
    if (!RebirthEligible(player))
    {
        if (err) *err = Acore::StringFormat("Rebirth is for Heroes at level {}. Finish this life first.",
                                            sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL));
        return false;
    }

    // The heirlooms: owned, earned in their own right, and no more of them
    // than the rank allows.
    std::vector<uint32> keep;
    for (uint32 id : heirlooms)
    {
        if (!id || std::find(keep.begin(), keep.end(), id) != keep.end())
            continue;
        auto itr = st.abilities.find(id);
        if (itr == st.abilities.end())
        {
            if (err) *err = "You can only carry an ability you own.";
            return false;
        }
        if (itr->second.source == GrantSource::Companion || itr->second.source == GrantSource::Talent)
        {
            if (err) *err = Acore::StringFormat("{} came with something else and cannot be carried on its own.",
                                                SpellName(id));
            return false;
        }
        keep.push_back(id);
    }
    if (keep.size() > MaxHeirlooms(st))
    {
        if (err) *err = Acore::StringFormat("You may carry {} heirloom{} into this Rebirth.",
                                            MaxHeirlooms(st), MaxHeirlooms(st) == 1 ? "" : "s");
        return false;
    }

    uint32 const costGold = RebirthCost(st);
    int32 const costCopper = int32(costGold) * GOLD;
    if (!player->HasEnoughMoney(costCopper))
    {
        if (err) *err = Acore::StringFormat("Rebirth costs {} gold. You have {}.", costGold, player->GetMoney() / GOLD);
        return false;
    }
    player->ModifyMoney(-costCopper);

    // A Rebirth ends any run the character is on. It is at the level cap, so
    // a run with a life left is finished; the new life can start a new one.
    if (st.run)
        EndRun(player, st.lives > 0 && RunGoalMet(st), true);

    uint32 const guid = player->GetGUID().GetCounter();
    GrantGuard bulk(_bulkCorrections);   // one push at the end, not one per spell

    uint32 const mailed = UnequipAllToBags(player);

    // The build: everything but the heirlooms.
    std::vector<uint32> ownedAbilities;
    for (auto const& [firstSpell, owned] : st.abilities)
        ownedAbilities.push_back(firstSpell);
    for (uint32 firstSpell : ownedAbilities)
    {
        if (std::find(keep.begin(), keep.end(), firstSpell) != keep.end())
            continue;
        if (AbilityEntry const* e = GetAbility(firstSpell))
            RemoveAbilityInternal(player, *e);
    }
    for (uint32 firstSpell : keep)
    {
        OwnedAbility& owned = st.abilities[firstSpell];
        owned.source = GrantSource::Heirloom;
        owned.locked = false;
        CharacterDatabase.Execute(
            "UPDATE cw_char_abilities SET source = {}, locked = 0 WHERE guid = {} AND first_spell = {}",
            uint32(GrantSource::Heirloom), guid, firstSpell);
    }

    std::vector<uint32> ownedTalents;
    for (auto const& [talentId, rank] : st.talents)
        ownedTalents.push_back(talentId);
    for (uint32 talentId : ownedTalents)
        if (TalentPoolEntry const* t = GetTalent(talentId))
            RemoveTalentInternal(player, *t);

    st.bans.clear();
    st.pity = 0;
    st.rerolls = 0;
    st.archetype = 0;
    CharacterDatabase.Execute("DELETE FROM cw_char_bans WHERE guid = {}", guid);

    // Stat points are earned by level and there are none at level 1.
    st.statAlloc = { 0, 0, 0, 0, 0 };
    ApplyStatMods(player);

    if (!keepQuests)
        ForgetQuests(player);

    // Level 1. GiveLevel downward reaches HandleLevelUp, which refuses to pay
    // for a level below the one already settled, so nothing is handed out
    // twice; the settled level is then moved down with the character so the
    // climb back up pays every level again.
    player->GiveLevel(1);
    player->InitTalentForLevel();
    player->SetUInt32Value(PLAYER_XP, 0);
    st.lastProcessedLevel = 1;

    ++st.rebirths;
    // the new life is on the path this character already walks
    if (st.mode == Mode::Classless)
    {
        st.abilityEssence = cfg.startingAbilityEssence + st.rebirths * cfg.rebirthLegacyAbilityEssence;
        st.talentEssence = st.rebirths * cfg.rebirthLegacyTalentEssence;
        SaveState(player);
    }
    else
    {
        st.abilityEssence = 0;
        st.talentEssence = 0;
        SaveState(player);
        GrantGuard noReveal(_revealSuppress);   // a starting hand, shown in bulk
        for (uint32 i = 0; i < cfg.wcStartingAbilities; ++i)
            RollAbility(player);
        SaveState(player);
    }

    UpdateAbilityRanks(player);
    SyncSpellbookTabs(player, true);
    ApplyRebirthMods(player);
    uint32 const newTitle = GrantRebirthTitles(player);

    // What the new life holds, in chat and as the addon's summary popup.
    uint32 const killPct = RebirthXpPct(player, true);
    uint32 const otherPct = RebirthXpPct(player, false);
    uint32 const statPct = std::min(cfg.rebirthStatPctPerRank * st.rebirths, cfg.rebirthStatPctMax);
    std::vector<std::string> carried;
    std::string carriedIds;
    for (uint32 id : keep)
    {
        carried.push_back(Acore::StringFormat("|cffff8800{}|r", SpellName(id)));
        carriedIds += Acore::StringFormat("{}{}", carriedIds.empty() ? "" : ",", id);
    }
    std::string const titleText = TitleText(player, newTitle);

    Msg(player, Acore::StringFormat("|cffff8800Rebirth {}.|r You begin a new life at level 1{}.",
        st.rebirths, carried.empty() ? "" : ", carrying " + JoinNames(carried)));
    Msg(player, Acore::StringFormat("Your rank grants |cff00ff00+{}%|r experience from kills and dungeons, "
        "|cff00ff00+{}%|r from quests, exploration and battlegrounds, and |cff00ff00+{}%|r to every primary stat.",
        killPct, otherPct, statPct));
    if (st.mode == Mode::Classless)
        Msg(player, Acore::StringFormat("You start with |cff00ff00{}|r Ability Essence and |cff00ff00{}|r Talent Essence.",
            st.abilityEssence, st.talentEssence));
    else
        Msg(player, "A new starting hand has been dealt.");
    if (!titleText.empty())
        Msg(player, Acore::StringFormat("New title: |cffffd100{}|r.", titleText));
    Msg(player, Acore::StringFormat("Your gold, bank, reputation, riding and flight paths are kept. {}{}",
        keepQuests ? "Your quest history is kept." : "Your quest history is cleared, so every quest pays again.",
        MailedNotice(mailed)));

    // "RB|rank|kill%|other%|stat%|questsKept|mailed|abilityEssence|talentEssence|
    //  heirlooms next time|new title|carried ids"
    PushAddon(player, Acore::StringFormat("RB|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}",
        st.rebirths, killPct, otherPct, statPct, keepQuests ? 1 : 0, mailed,
        st.mode == Mode::Classless ? st.abilityEssence : 0, st.mode == Mode::Classless ? st.talentEssence : 0,
        MaxHeirlooms(st), titleText, carriedIds));

    // Where this character first stood.
    player->TeleportTo(player->GetStartPosition());
    return true;
}

// =========================================================================
// Challenge runs: a Wildcard life under one rule, with lives.
//
// Sends the creatures around a Hero again for the view their run now gives
// them (ClasslessChallenges.cpp).
void CW_RefreshViewsAround(Player* player);

// The rules themselves are hooks in ClasslessChallenges.cpp. This is the run:
// starting one, the lives, the end, and
// the two rules that need the manager's state (Nemesis marks, the hunter).
// =========================================================================
namespace
{
    constexpr uint32 UNBROKEN_TITLE = 185;        // "the Unbroken": a run with no life lost (TITLES, gen_forged_spells.py)
    // Pursued: the next hunter is a random 15 to 30 minutes of played time
    // away. The countdown lives in runData, in seconds, so it survives a
    // logout; 0 means a hunter is due or out.
    constexpr uint32 HUNTER_MIN_S = 15 * MINUTE;
    constexpr uint32 HUNTER_MAX_S = 30 * MINUTE;
    constexpr uint32 HUNTER_LOGIN_GRACE_S = 15;   // a hunter due at logout waits out the loading screen
    uint32 NextHunterIn() { return urand(HUNTER_MIN_S, HUNTER_MAX_S); }
    constexpr uint8  NEMESIS_LEVEL_CAP = 83;   // the highest level base stats exist for
    // How much bigger a nemesis is than its kind, the one cue the client
    // cannot ignore: half again at the first death, more with every death
    // after, up to twice its size.
    constexpr float  NEMESIS_SCALE_FIRST = 1.5f;
    constexpr float  NEMESIS_SCALE_PER_DEATH = 0.15f;
    constexpr float  NEMESIS_SCALE_MAX = 2.0f;

    std::vector<Challenge> const CHALLENGES = {
        // id, key, name, lives, rule, gold, title (TITLES in gen_forged_spells.py), the reward
        // line (a forged recipe flagged `reward`), how the rule plays in full, and tips. In the
        // last two, " ^ " starts a new paragraph and ~Words~ is a heading: the addon draws them. Lives follow how often the rule itself kills:
        // five where the world is turned up, three where the fight changes shape, one only where
        // the rule IS death. The list is in the order the picker shows it.
        { 1,  "nemesis",         "Nemesis",         UNLIMITED_LIVES, "Unlimited lives. The creature that kills you becomes your nemesis, a rare elite at least {nemesis_levels} levels above you that only you can see. Every nemesis you slay adds its level to your Vengeance. Reach level 80 with {vengeance} Vengeance to finish.", 500, 186, "mark_of_the_nemesis",
          "~Your nemesis~ You have unlimited lives on this run, and a death takes nothing from you. The creature that kills you becomes your nemesis instead, that one creature, for you alone. It waits for you where it lives as a rare elite {nemesis_levels} levels above you, or at its own level if that is higher, and it stays at least that far above you as you level, so every miss, dodge and resist in the fight is a real higher level foe's. ^ It wears a red arrow over its head, shows as a rare elite on your target frame and is on your minimap. Other players see and fight it as it always was. ^ ~Strengths and weaknesses~ Each nemesis has a strength and a weakness. You learn its strengths when a fight with it starts, and its weakness when you find it. Each time it kills you again it grows larger, up to twice its size, and gains another strength, up to three. ^ ~Swear Vendetta~ You learn it on this run. It makes a nemesis of a creature you choose in the open world, at your level or above, and not an elite or a boss. It becomes a Sworn nemesis, {sworn_levels} levels above you (or at its own level if that is higher), with Bloodlust, one more strength and a weakness. You can have one Sworn nemesis at a time, and swear again every {sworn_cooldown} minutes. ^ ~The kill~ Kill a nemesis, alone or with your pet, and you get the experience of an elite of its level with {nemesis_bonus} more, or {sworn_bonus} more for a Sworn one. It drops classless gear as often as a rare, heirloom roll included, and a Sworn one always drops a piece. It gives Vengeance: {marked_vengeance}, or {sworn_vengeance} for a Sworn one. If you are dead when it falls, the mark stays. ^ ~Trophies~ Each kill also drops a trophy of one of its strengths, chosen at random, with a star for each strength it had and one more if it was Sworn, up to three. Trophies work from your bags for the rest of the run, and all of them add up. You can carry {trophy_max}. Another waits until you destroy one, and one that finds your bags full waits for room. They cannot leave your bags: no bank, trade, mail or sale. ^ ~Finishing~ Reach level 80 with {vengeance} Vengeance. Reaching 80 first does not end the run, it ends when your Vengeance reaches the mark. When you finish, the best trophy of each kind adds its stars to your Nemesis Charm, up to five in each. The charm is yours for good: it works from your bags, and it cannot leave them or be destroyed. A run that ends unfinished loses its trophies. ^ ~No nemesis~ Deaths in dungeons and raids make no nemesis, and neither do deaths to elites, bosses, pets, totems or summoned creatures.",
          "Remember what killed you and where. Your nemesis waits where it lives and stays above your level, so go back when you are ready for a harder fight rather than waiting for it to be easy. ^ Every death to it makes it larger and stronger. ^ Hover the challenge tracker for what you have learned of each nemesis and where it lives. The world map marks it too. ^ A Sworn nemesis is worth more Vengeance and a better trophy." },
        { 2,  "elite_world",     "Elite World",     5, "Every enemy is an elite for you, with elite health, damage and experience.", 750, 187, "giantsbane",
          "Every enemy you can fight is an elite for you alone, from the moment it comes into sight. You see the health this realm gives elites and the elite border on your target frame, it hits you and your pet with an elite's damage, melee and spells alike, it takes as many hits as an elite to bring down, and it pays you elite experience and drops classless gear as often as a rare, heirloom roll included. Rares are rare elites. Enemies that are already elite, rare elite or bosses are left as they are, in dungeons too, and pets, totems, summoned creatures, critters and civilians never change. Other players see and fight every one of them as it always was. Pull one at a time, and use every stun, slow and snare you own.",
          "Pull one enemy at a time and rest between fights. Stuns, fears, slows and snares matter far more than usual. Anything that would be a fair fight on your own is now a group fight, so find others for it." },
        { 14, "legion",          "Legion",          4, "Every enemy calls two more of its kind to its side the first time it engages you. More to kill, more XP, more ways to die.", 650, 191, "one_against_many",
          "The first time an enemy engages you or your pet, two more of its kind appear beside it and join the fight. An enemy calls only once in its life, even if it resets and is pulled again. They give experience and loot like any other of their kind, and leave after five minutes out of combat. The reinforcements fight only you, so no one else can harm them and they harm no one else. Reinforcements never call reinforcements of their own. Bosses, critters, civilians, pets, totems and summoned creatures never call at all.",
          "Fight where you have room to back away, and open with abilities that hit several enemies at once. Pull from range so you see the reinforcements coming, and keep away from other groups, since any of them that wanders in calls two more." },
        { 4,  "pursued",         "Pursued",         3, "Every 15 to 30 minutes of play an elite hunter two levels above you finds you and chases you until one of you dies or you change maps.", 600, 189, "turnabout",
          "Every 15 to 30 minutes of played time, counted while you are alive, a Relentless Hunter appears near you at random. It is a rare elite two levels above you, up to level 83, and it chases you until one of you dies. Killing it gives elite experience and starts the clock for the next one. If it kills you, or any death costs you a life, it leaves and a new clock starts. Changing maps, into a dungeon or across to another continent, leaves it behind and starts a new clock too. The clock keeps its place when you log out, and a hunter that was on you when you logged out finds you again 15 seconds after you log back in. Only you and your pet can harm it, and it harms no one else. Battlegrounds and arenas are safe from it.",
          "Keep a defensive ability and a healing option ready at all times, because the hunter can arrive in the middle of another fight. Finish fights quickly, and when the hunter comes, kill it before anything else joins in." },
        { 15, "hourglass",       "Hourglass",       3, "A level clock. Gain a level every 30 minutes played or lose a life. The clock resets with every level, runs 20 minutes below level 20 and 45 past 60.", 500, 192, "rewind",
          "Every level has a time limit, counted while you are logged in and alive, and paused in battlegrounds and arenas. Below level 20 you have 20 minutes per level, from 20 to 60 you have 30, and past 60 you have 45. A warning comes with five minutes left. If time runs out you lose a life and the clock restarts on the same level. Reaching the next level resets the clock, and so does any death that costs a life.",
          "Quest in zones at your level and run dungeons to keep the pace up, and save long trips between zones for the start of a level. The clock only counts while you are logged in and alive, so logging out pauses it." },
        { 5,  "glass",           "Glass",           3, "Your health is halved. Your damage is up by a third.", 400, 190, "shatterpoint",
          "Your maximum health is halved for the whole run, and all the damage you deal yourself, melee, spells and damage over time, is a third stronger. Your pet's damage is not. Enemies die faster, and so do you. Each point of Stamina gives half its usual health, so anything that keeps enemies away from you matters more than ever.",
          "Favor abilities that keep enemies stunned, slowed or at range, since Stamina gives only half its usual health. Keep a heal or a shield for emergencies, and do not take on more than one enemy at a time if you can help it." },
        { 16, "spiteful",        "Spiteful",        3, "Every creature you damage reflects a fifth of that damage back at you.", 450, 193, "spite_mirror",
          "Every time you damage a creature, a fifth of the damage it takes comes straight back to you, damage over time included. Big hits come back big. The reflected damage ignores your armor and absorb shields, so only healing keeps you ahead of it. Players, pets and summoned creatures never reflect.",
          "Healing over time keeps you ahead of what comes back, and damage your pet deals is never reflected, so a pet does the risky work for free. The reflection is the same share of every hit, so a fast kill costs no more than a slow one." },
        { 17, "bloodpact",       "Bloodpact",       3, "Healing from spells, potions and other players is halved. The damage you deal heals you for 15% of it.", 450, 194, "sanguine_pact",
          "Every heal you receive is halved, whether it comes from your own spells, a potion or another player, heals over time included. Food, drink and natural regeneration are not. In return, all the damage you deal yourself, damage over time included, heals you for 15% of what it dealt. Your pet's damage does not. Fighting is how you stay alive.",
          "Abilities that hit often heal you the most. Recover by fighting or by eating, and do not count on potions or healers to save you, since both are halved." },
        { 18, "berserker",       "Berserker",       3, "Below 35% health you deal double damage and your hits break snares. Above 75% you deal 30% less.", 450, 195, "brink",
          "Below 35% health all the damage you deal yourself is doubled, damage over time included, and every hit you land while that low breaks the snares on you. Roots are not broken. Above 75% health your damage is reduced by 30%. Between the two you fight as normal. Your pet's damage is not affected. The rule rewards fighting hurt and punishes playing it safe.",
          "Learn when not to heal. Save your hardest hitting abilities for when you are below 35% health, and keep a shield or a burst of healing for when you are about to die rather than for topping up." },
        { 19, "ironman",         "Ironman",         3, "Only white and grey gear can be worn. Anything better is refused.", 500, 196, "ironbound",
          "Only common and poor quality gear, white and grey, can be worn. When the run starts anything better is moved to your bags, or mailed to you if your bags are full, and from then on it cannot be equipped. Weapons count. Your stats, abilities and talents carry you, not your gear.",
          "Vendors in every town sell white weapons and armor, so replace yours as you level. Spend stat points where your gear is weakest, and value talents and abilities that add damage or armor." },
        { 20, "big_game_hunter", "Big Game Hunter", 3, "Normal enemies give no XP. Elites, rares and bosses give full, quests give double.", 400, 197, "trophy_hunt",
          "Normal enemies give no experience at all. Elite, rare and boss enemies give their full experience, and quests give double, Dungeon Finder rewards included. Exploration and battleground experience are unchanged. Hunt the dangerous things, run the dungeons, and do the quests.",
          "Look for elite quest areas and dungeons at your level, and pick up every quest you find, since quests pay double. Group up for elites you cannot take alone." },
        { 21, "dealt_hand",      "Dealt Hand",      UNLIMITED_LIVES, "Wildcard Heroes only. Unlimited lives. No rerolls, starting hand included. You play every ability and talent the Wildcard deals you.", 500, 198, "loaded_die",
          "This run is for Wildcard Heroes, and it has unlimited lives, so a death never ends it. From the moment it starts nothing can be rerolled. Not the starting hand, not the abilities and talents dealt as you level, and no Reroll Scroll changes that. The reroll charges you earn each level still build up, and they are yours to spend when the run ends.",
          "Read every ability you are dealt and find the few that work together, then build around them. Talents are dealt too, so look over My Build after each level. Stat points are still yours to place, so use them to cover what the hand is missing.",
          Mode::Wildcard },
        { 3,  "hardcore",        "Hardcore",        1, "One life, plus your extra life if you hold one. When it is gone the run ends.", 1000, 188, "last_breath",
          "You have one life, two if you hold an extra life when you start. When the last is lost the run is over, though you keep your level, gear and build and simply carry on without the rule. Deaths in battlegrounds and arenas, and while you are dueling, do not count. The largest gold reward of any challenge.",
          "Know your escape abilities and when to use them, avoid fights you are not sure of, and rest to full before every pull. Duels, battlegrounds and arenas cost nothing, so they are safe places to practice." },
    };

    // true when the title is new to this character
    bool GrantTitle(Player* player, uint32 titleId)
    {
        if (!titleId)
            return false;
        CharTitlesEntry const* title = sCharTitlesStore.LookupEntry(titleId);
        if (!title)
        {
            // The module's titles reach the server through chartitles_dbc in
            // cw_spells_forged.sql, read at startup. Missing here means the
            // SQL was not applied, or the worldserver has not restarted since.
            LOG_WARN("module.classless",
                     "mod-classless-wildcard: title {} is not loaded; apply cw_spells_forged.sql and restart",
                     titleId);
            return false;
        }
        if (player->HasTitle(title))
            return false;
        player->SetTitle(title);
        return true;
    }
}

std::vector<Challenge> const& ClasslessMgr::Challenges()
{
    return CHALLENGES;
}

namespace
{
    std::string CountWord(uint32 n)
    {
        static char const* const words[] = { "no", "one", "two", "three", "four", "five", "six", "seven",
                                             "eight", "nine", "ten" };
        return n < 11 ? words[n] : std::to_string(n);
    }

    // a share of a level, as a sentence says it
    std::string LevelShare(uint32 pct)
    {
        switch (pct)
        {
            case 10:  return "a tenth of a level";
            case 20:  return "a fifth of a level";
            case 25:  return "a quarter of a level";
            case 50:  return "half a level";
            case 75:  return "three quarters of a level";
            case 100: return "a full level";
            default:  return Acore::StringFormat("{}% of a level", pct);
        }
    }

    // a multiple of its level, as a sentence says it
    std::string TimesLevel(uint32 pct)
    {
        switch (pct)
        {
            case 100: return "its level";
            case 150: return "one and a half times its level";
            case 200: return "twice its level";
            case 300: return "three times its level";
            default:  return Acore::StringFormat("{}% of its level", pct);
        }
    }
}

std::string ClasslessMgr::ChallengeText(char const* raw) const
{
    std::string text = raw ? raw : "";
    auto fill = [&text](std::string const& token, std::string const& value)
    {
        for (size_t at = text.find(token); at != std::string::npos; at = text.find(token, at + value.size()))
            text.replace(at, token.size(), value);
    };
    fill("{nemesis_levels}", CountWord(cfg.nemesisMarkedLevels));
    fill("{nemesis_bonus}", LevelShare(cfg.nemesisMarkedBonusXpPct));
    fill("{sworn_levels}", CountWord(cfg.nemesisSwornLevels));
    fill("{sworn_bonus}", LevelShare(cfg.nemesisSwornBonusXpPct));
    fill("{sworn_cooldown}", std::to_string(cfg.nemesisSwornCooldownMin));
    fill("{marked_vengeance}", TimesLevel(100));
    fill("{sworn_vengeance}", TimesLevel(cfg.nemesisSwornVengeancePct));
    fill("{vengeance}", std::to_string(cfg.nemesisVengeanceToFinish));
    fill("{trophy_max}", CountWord(cfg.nemesisTrophyMax));
    return text;
}

Challenge const* ClasslessMgr::GetChallenge(uint8 id)
{
    for (Challenge const& c : CHALLENGES)
        if (c.id == id)
            return &c;
    return nullptr;
}

bool ClasslessMgr::OnRun(Player* player, ChallengeId id)
{
    CharState* st = player ? FindState(player) : nullptr;
    return st && !st->exempt && st->run == uint8(id);
}

bool ClasslessMgr::StartRun(Player* player, uint8 challengeId, std::string* err)
{
    CharState& st = GetState(player);
    Challenge const* ch = GetChallenge(challengeId);
    if (st.exempt)
    {
        if (err) *err = "This character does not walk the Hero's path.";
        return false;
    }
    if (!ch)
    {
        if (err) *err = "That challenge does not exist.";
        return false;
    }
    if (st.run)
    {
        if (err) *err = Acore::StringFormat("You are already on a run: {}. Finish it first{}.",
                                            GetChallenge(st.run) ? GetChallenge(st.run)->name : "a challenge",
                                            st.livesMax == UNLIMITED_LIVES ? "" : ", or run out of lives");
        return false;
    }

    // Before ModeChoiceDeadline, the same window as the path itself, and on
    // the path the character already walks.
    if (player->GetLevel() >= cfg.modeChoiceDeadline)
    {
        if (err) *err = Acore::StringFormat("Challenge runs start before level {}.", uint32(cfg.modeChoiceDeadline));
        return false;
    }
    if (st.mode == Mode::Unchosen)
    {
        if (err) *err = "Choose your path first.";
        return false;
    }
    // A challenge built on one path's mechanics is for that path only; the
    // run never changes the path to fit.
    if (ch->path != Mode::Unchosen && st.mode != ch->path)
    {
        if (err) *err = Acore::StringFormat("{} is for {} Heroes.", ch->name,
                                            ch->path == Mode::Wildcard ? "Wildcard" : "Classless");
        return false;
    }

    st.run = ch->id;
    TagRun(player, st.run);
    if (ch->lives == UNLIMITED_LIVES)
        st.livesMax = UNLIMITED_LIVES;  // nothing to add to: an extra life waits for the next run
    else
    {
        st.livesMax = ch->lives + st.extraLife;
        st.extraLife = 0;
    }
    st.lives = st.livesMax;
    st.runData = st.run == uint8(ChallengeId::Pursued) ? NextHunterIn() : 0;
    for (auto const& [spawnId, mark] : st.nemeses)
        ClearNemesisTrack(player, spawnId);
    st.nemeses.clear();
    SaveNemeses(player->GetGUID(), st);
    PushNemesisGuids(player);
    st.nemesisHeads.clear();
    SaveNemesisHeads(player->GetGUID(), st);
    st.nemesisVengeance = 0;
    SaveNemesisRun(player->GetGUID(), st);
    st.hunterTimerMs = 0;
    CW_RefreshViewsAround(player);   // Elite World and Nemesis are drawn per player

    uint32 mailed = 0;
    switch (ChallengeId(st.run))
    {
        case ChallengeId::Glass:
            player->UpdateMaxHealth();
            break;
        case ChallengeId::Ironman:
        {
            // whatever is worn above white comes off now; the equip hook
            // refuses it from here on
            std::vector<uint8> slots;
            for (uint8 slot = EQUIPMENT_SLOT_START; slot < EQUIPMENT_SLOT_END; ++slot)
                if (Item* item = player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
                    if (item->GetTemplate()->Quality > ITEM_QUALITY_NORMAL)
                        slots.push_back(slot);
            mailed = UnequipToBags(player, slots, "Ironman",
                "Your bags were full when your Ironman run began. This was on your back.");
            break;
        }
        default:
            break;
    }

    SaveState(player);
    if (st.livesMax == UNLIMITED_LIVES)
        Msg(player, Acore::StringFormat("|cffffd100{}|r begins. {}{}", ch->name, ChallengeText(ch->rule), MailedNotice(mailed)));
    else
        Msg(player, Acore::StringFormat("|cffffd100{}|r begins. {} You have {} {}.{}",
            ch->name, ChallengeText(ch->rule), uint32(st.lives), st.lives == 1 ? "life" : "lives", MailedNotice(mailed)));
    PushRunTracker(player);
    return true;
}

void ClasslessMgr::LoseLife(Player* player, Unit* killer)
{
    CharState* st = player ? FindState(player) : nullptr;
    if (!st || !st->run || st->exempt)
        return;
    // A death the rule does not count: these would otherwise be the cheapest
    // way to throw a run, or to end someone else's.
    if (player->InBattleground() || player->InArena() || player->duel)
        return;
    Challenge const* ch = GetChallenge(st->run);
    if (!ch)
        return;

    // An unlimited run counts its deaths in runData instead, for the record
    // and for the Unbroken title.
    bool const unlimited = st->livesMax == UNLIMITED_LIVES;
    if (unlimited)
        ++st->runData;
    else if (st->lives)
        --st->lives;

    std::string what;
    switch (ChallengeId(st->run))
    {
        case ChallengeId::Nemesis:
            if (Creature* creature = killer ? killer->ToCreature() : nullptr)
                what = MarkNemesis(player, creature);
            break;
        case ChallengeId::Hourglass:
            st->runData = 0;    // the clock starts again with the new life
            what = "The clock starts again.";
            break;
        case ChallengeId::Pursued:
            DespawnHunter(player);   // the one that got you leaves; the clock brings the next
            st->runData = NextHunterIn();
            st->hunterTimerMs = 0;
            what = "The hunter leaves you where you fell. Another is coming.";
            break;
        default:
            break;
    }

    SaveState(player);
    PushAddon(player, Acore::StringFormat("RD|{}|{}|{}", uint32(st->lives), uint32(st->livesMax), what));
    PushRunTracker(player);
    if (unlimited)
        Msg(player, what.empty()
            ? Acore::StringFormat("|cffff4444You died.|r {} goes on.", ch->name)
            : Acore::StringFormat("|cffff4444You died.|r {}: {}", ch->name, what));
    else
        Msg(player, Acore::StringFormat("|cffff4444A life lost.|r {}: {} of {} {} left.{}{}",
            ch->name, uint32(st->lives), uint32(st->livesMax), st->livesMax == 1 ? "life" : "lives",
            what.empty() ? "" : " ", what));

    if (!unlimited && !st->lives)
        EndRun(player, false);
}

void ClasslessMgr::EndRun(Player* player, bool finished, bool byRebirth)
{
    CharState& st = GetState(player);
    Challenge const* ch = GetChallenge(st.run);
    if (!ch)
        return;

    uint8 const level = player->GetLevel();
    bool const unlimited = st.livesMax == UNLIMITED_LIVES;
    uint8 const used = unlimited ? uint8(std::min<uint32>(st.runData, 255))
                                 : (st.livesMax > st.lives ? st.livesMax - st.lives : 0);
    uint32 shards = level + (level > 60 ? uint32(level - 60) : 0);
    if (!used)
        shards += shards / 3;
    st.shards += shards;

    uint32 gold = 0;
    bool repeat = false;
    uint32 rewardSpell = 0;              // the reward ability, when it is new to this character
    std::string titleText, unbrokenText; // titles new to this character
    uint8 const livesLeft = st.lives, livesMax = st.livesMax;
    if (finished)
    {
        // Gold for the first finish only; a repeat pays shards.
        auto const prior = st.runBest.find(ch->id);
        repeat = prior != st.runBest.end() && prior->second.second;
        if (!repeat)
        {
            gold = ch->rewardGold;
            player->ModifyMoney(int32(gold) * GOLD);
        }
        if (GrantTitle(player, ch->titleId))
            titleText = TitleText(player, ch->titleId);
        if (!used && GrantTitle(player, UNBROKEN_TITLE))
            unbrokenText = TitleText(player, UNBROKEN_TITLE);
        // The reward line, as an heirloom: it exists nowhere else and it
        // comes along through every Rebirth after this one.
        if (ch->rewardRecipe && *ch->rewardRecipe)
            if (uint32 const first = ForgedLine(ch->rewardRecipe))
                if (AbilityEntry const* e = GetAbility(first))
                    if (!st.abilities.count(first))
                    {
                        // announced below, with the rest of the rewards
                        GrantAbilityInternal(player, *e, GrantSource::Heirloom, true, false);
                        rewardSpell = first;
                    }
    }

    CharacterDatabase.Execute(
        "INSERT INTO cw_char_runs (guid, challenge, level_reached, lives_used, finished, finished_at) "
        "VALUES ({}, {}, {}, {}, {}, UNIX_TIMESTAMP())",
        player->GetGUID().GetCounter(), uint32(ch->id), uint32(level), uint32(used), finished ? 1 : 0);
    auto& best = st.runBest[ch->id];
    best.first = std::max(best.first, level);
    best.second = best.second || finished;

    // The rule lifts.
    uint8 const run = st.run;
    st.run = 0;
    TagRun(player, 0);
    st.lives = 0;
    st.livesMax = 0;
    st.runData = 0;
    for (auto const& [spawnId, mark] : st.nemeses)
        ClearNemesisTrack(player, spawnId);
    DespawnNemesisCopies(player);
    if (player->HasSpell(SWEAR_VENDETTA_SPELL))
        player->removeSpell(SWEAR_VENDETTA_SPELL, SPEC_MASK_ALL, false);
    if (run == uint8(ChallengeId::Nemesis))
        EndNemesisTrophies(player, finished);
    st.nemeses.clear();
    SaveNemeses(player->GetGUID(), st);
    PushNemesisGuids(player);
    PushNemesisList(player);   // the empty list: the tracker and the map pins clear
    st.nemesisHeads.clear();
    SaveNemesisHeads(player->GetGUID(), st);
    DespawnHunter(player);
    CW_RefreshViewsAround(player);   // Elite World and Nemesis are drawn per player
    switch (ChallengeId(run))
    {
        case ChallengeId::Glass:
            player->UpdateMaxHealth();
            break;
        default:
            break;
    }

    SaveState(player);
    // "RE|finished|level|shards|gold|name|challenge|lives left|lives max|
    //  reward spell (new only)|title (new only)|Unbroken title (new only)|repeat|
    //  deaths (lives used, or deaths on an unlimited run)|ended by a Rebirth"
    PushAddon(player, Acore::StringFormat("RE|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}",
        finished ? 1 : 0, uint32(level), shards, gold, ch->name, uint32(ch->id),
        uint32(livesLeft), uint32(livesMax), rewardSpell, titleText, unbrokenText, repeat ? 1 : 0,
        uint32(used), byRebirth ? 1 : 0));
    PushRunTracker(player);   // run 0: the tracker goes away

    std::string const earned = Acore::StringFormat("|cffffffff{}|r shard{}{}", shards, shards == 1 ? "" : "s",
        gold ? Acore::StringFormat(" and |cffffffff{}|r gold", gold) : std::string());
    if (finished)
    {
        if (unlimited)
            Msg(player, Acore::StringFormat("|cff00ff00Challenge complete: {}.|r You reached level {} after {} {}. "
                "The rule lifts.", ch->name, uint32(level), uint32(used), used == 1 ? "death" : "deaths"));
        else
            Msg(player, Acore::StringFormat("|cff00ff00Challenge complete: {}.|r You reached level {} with {} of {} {} left. "
                "The rule lifts.", ch->name, uint32(level), uint32(livesLeft), uint32(livesMax),
                livesMax == 1 ? "life" : "lives"));
        Msg(player, Acore::StringFormat("You earn {}.{}", earned,
            repeat ? " Gold is paid for the first finish only." : ""));
        if (rewardSpell)
            Msg(player, Acore::StringFormat("|cffa335ee{}|r is yours as an heirloom: usable from level 1 and kept "
                "through every Rebirth.", SpellName(rewardSpell)));
        if (!titleText.empty())
            Msg(player, Acore::StringFormat("New title: |cffffd100{}|r.", titleText));
        if (!used)
            Msg(player, Acore::StringFormat("{}: a third more shards{}.", unlimited ? "Not a single death" : "Not a life lost",
                unbrokenText.empty() ? ""
                : Acore::StringFormat(", and the title |cffffd100{}|r", unbrokenText)));
    }
    else if (byRebirth)
        Msg(player, Acore::StringFormat("|cffff4444Challenge over: {}.|r Your Rebirth ends the run at level {}. "
            "You earn {}. The rule lifts.", ch->name, uint32(level), earned));
    else
        Msg(player, Acore::StringFormat("|cffff4444Challenge over: {}.|r Your last life was lost at level {}. "
            "You earn {}. The rule lifts; your level, gear and build stay.",
            ch->name, uint32(level), earned));
}

bool ClasslessMgr::BuyExtraLife(Player* player, std::string* err)
{
    CharState& st = GetState(player);
    if (st.extraLife)
    {
        if (err) *err = "You already hold an extra life for your next run.";
        return false;
    }
    if (st.shards < EXTRA_LIFE_SHARDS)
    {
        if (err) *err = Acore::StringFormat("An extra life costs {} shards. You have {}.", EXTRA_LIFE_SHARDS, st.shards);
        return false;
    }
    st.shards -= EXTRA_LIFE_SHARDS;
    st.extraLife = 1;
    SaveState(player);
    Msg(player, "An extra life, for your next run.");
    return true;
}

// ---- Nemesis --------------------------------------------------------------
void CW_ReLevelCreature(Creature* creature, uint8 level, uint32 rank);
bool CW_EliteWorldCandidate(Creature const* creature);
void CW_DropFight(Creature* creature, Unit* other);

// A new or lifted mark changes how the original is drawn for its Hero (hidden
// while it is their nemesis), so it is sent again.
void ClasslessMgr::ApplyNemesisTo(Creature* creature, NemesisMark const& /*mark*/)
{
    RefreshChallengeView(creature);
}

namespace
{
    struct CW_RunTag : DataMap::Base
    {
        uint8 run = 0;
    };
}

void ClasslessMgr::TagRun(Player* player, uint8 run)
{
    if (player)
        player->CustomData.GetDefault<CW_RunTag>("cw_run")->run = run;
}

bool ClasslessMgr::ChallengeViewOf(Player* viewer, Creature const* creature, ChallengeView& out)
{
    CW_RunTag const* tag = viewer ? viewer->CustomData.Get<CW_RunTag>("cw_run") : nullptr;
    if (!tag || tag->run != uint8(ChallengeId::EliteWorld))
        return false;
    CharState* st = FindState(viewer);
    if (!st || !st->run || !creature)
        return false;
    if (st->run == uint8(ChallengeId::EliteWorld))
    {
        if (!CW_EliteWorldCandidate(creature) || creature->IsFriendlyTo(viewer))
            return false;
        out.level = creature->GetLevel();
        out.rank = creature->GetCreatureTemplate()->rank == CREATURE_ELITE_RARE
            ? uint32(CREATURE_ELITE_RAREELITE) : uint32(CREATURE_ELITE_ELITE);
        out.scale = 1.0f;
        return true;
    }
    return false;
}

void ClasslessMgr::RefreshChallengeView(Creature* creature)
{
    if (!creature)
        return;
    for (uint32 index : { uint32(OBJECT_FIELD_SCALE_X), uint32(UNIT_FIELD_LEVEL),
                          uint32(UNIT_FIELD_HEALTH), uint32(UNIT_FIELD_MAXHEALTH),
                          uint32(UNIT_FIELD_DISPLAYID), uint32(UNIT_FIELD_FLAGS),
                          uint32(UNIT_VIRTUAL_ITEM_SLOT_ID), uint32(UNIT_VIRTUAL_ITEM_SLOT_ID + 1),
                          uint32(UNIT_VIRTUAL_ITEM_SLOT_ID + 2), uint32(UNIT_FIELD_MOUNTDISPLAYID) })
        creature->ForceValuesUpdateAtIndex(index);
}

namespace
{
    // Kept on the copy itself, so it goes with it: its Hero and its spawn.
    struct CW_NemesisCopy : DataMap::Base
    {
        ObjectGuid owner;
        uint32 spawnId = 0;
    };
}

ObjectGuid ClasslessMgr::NemesisCopyOwner(Creature const* creature, uint32* spawnId)
{
    CW_NemesisCopy const* tag = creature ? creature->CustomData.Get<CW_NemesisCopy>("cw_nemesis_copy") : nullptr;
    if (spawnId)
        *spawnId = tag ? tag->spawnId : 0;
    return tag ? tag->owner : ObjectGuid::Empty;
}

bool ClasslessMgr::IsNemesisOriginalOf(Player* viewer, Creature const* creature)
{
    if (!viewer || !creature || !creature->GetSpawnId())
        return false;
    CW_RunTag const* tag = viewer->CustomData.Get<CW_RunTag>("cw_run");
    if (!tag || tag->run != uint8(ChallengeId::Nemesis))
        return false;
    CharState* st = FindState(viewer);
    return st && st->nemeses.count(creature->GetSpawnId());
}

// The copy a Hero fights: their nemesis, made for them alone at their level
// plus its offset with rare elite stats, where the creature spawns. The
// core's visible-to-summoner-only keeps it from every other client; it
// despawns 60 seconds after death, for its loot.
Creature* ClasslessMgr::SpawnNemesisCopy(Player* player, uint32 spawnId, NemesisMark const& mark, Position const* at)
{
    CreatureData const* data = sObjectMgr->GetCreatureData(spawnId);
    if (!data || data->mapid != player->GetMapId())
        return nullptr;
    Position const pos(data->posX, data->posY, data->posZ, data->orientation);
    TempSummon* copy = player->SummonCreature(mark.entry, at ? *at : pos, TEMPSUMMON_CORPSE_TIMED_DESPAWN,
                                              60 * IN_MILLISECONDS, 0, nullptr, true);
    if (!copy)
        return nullptr;
    CW_NemesisCopy* tag = copy->CustomData.GetDefault<CW_NemesisCopy>("cw_nemesis_copy");
    tag->owner = player->GetGUID();
    tag->spawnId = spawnId;
    ResyncNemesisCopy(player, copy, mark, true);
    copy->SetHomePosition(pos);
    copy->SetReactState(REACT_AGGRESSIVE);
    return copy;
}

// Its level follows the Hero's, its size its deaths. Rebuilt when it is made,
// and after that only when the Hero's level has moved and it is not fighting
// (rebuilding fills its health).
uint8 ClasslessMgr::NemesisCopyLevel(Player* player, NemesisMark const& mark) const
{
    uint32 level = uint32(player->GetLevel()) + mark.levels;
    if (CreatureTemplate const* tmpl = sObjectMgr->GetCreatureTemplate(mark.entry))
        level = std::max<uint32>(level, tmpl->maxlevel);
    return uint8(std::min<uint32>(level, NEMESIS_LEVEL_CAP));
}

void ClasslessMgr::ResyncNemesisCopy(Player* player, Creature* copy, NemesisMark const& mark, bool made)
{
    uint8 const level = NemesisCopyLevel(player, mark);
    if (made || (copy->GetLevel() != level && !copy->IsInCombat()))
        CW_ReLevelCreature(copy, level, CREATURE_ELITE_RAREELITE);
    uint32 const deaths = std::max<uint32>(mark.kills, 1);
    float const grow = std::min(NEMESIS_SCALE_FIRST + NEMESIS_SCALE_PER_DEATH * float(deaths - 1), NEMESIS_SCALE_MAX);
    copy->SetObjectScale(copy->GetNativeObjectScale() * grow);
    // Bloodlust: faster swings and casts, once, on the copy (no one else's)
    if (made && mark.Has(NS_BLOODLUST))
    {
        float const haste = 1.0f + float(cfg.nemesisBloodlustPct) / 100.0f;
        for (WeaponAttackType type : { BASE_ATTACK, OFF_ATTACK, RANGED_ATTACK })
            copy->SetAttackTime(type, uint32(float(copy->GetAttackTime(type)) / haste));
        copy->ApplyCastTimePercentMod(float(cfg.nemesisBloodlustPct), true);
    }
}

// ---- traits ----------------------------------------------------------------
char const* ClasslessMgr::NemesisStrengthName(uint8 strength)
{
    static char const* const names[NS_COUNT] = { "", "Bloodlust", "Ironhide", "Spellward", "Venomous",
                                                  "Unyielding", "Warband", "Relentless" };
    return strength < NS_COUNT ? names[strength] : "";
}

char const* ClasslessMgr::NemesisWeaknessName(uint8 weakness)
{
    static char const* const names[NW_COUNT] = { "", "fire", "frost", "shadow", "nature", "arcane", "holy",
                                                 "brittle", "cowardly" };
    return weakness < NW_COUNT ? names[weakness] : "";
}

// A strength it does not have yet, in its first empty slot; none past three.
void ClasslessMgr::AddNemesisStrength(NemesisMark& mark)
{
    std::vector<uint8> open;
    for (uint8 s = NS_BLOODLUST; s < NS_COUNT; ++s)
        if (!mark.Has(s))
            open.push_back(s);
    for (uint8& slot : mark.strengths)
        if (slot == NS_NONE)
        {
            if (!open.empty())
                slot = open[urand(0, uint32(open.size()) - 1)];
            return;
        }
}

uint8 ClasslessMgr::RollNemesisWeakness()
{
    return uint8(urand(NW_FIRE, NW_COUNT - 1));
}

NemesisMark* ClasslessMgr::MarkOfCopy(Creature const* copy, Player* owner)
{
    uint32 spawnId = 0;
    if (!owner || NemesisCopyOwner(copy, &spawnId) != owner->GetGUID())
        return nullptr;
    CharState* st = FindState(owner);
    if (!st)
        return nullptr;
    auto itr = st->nemeses.find(spawnId);
    return itr != st->nemeses.end() ? &itr->second : nullptr;
}

bool ClasslessMgr::LearnNemesis(Player* player, Creature const* copy, uint8 what)
{
    NemesisMark* mark = MarkOfCopy(copy, player);
    if (!mark || (mark->learned & what))
        return false;
    mark->learned |= what;
    if (CharState* st = FindState(player))
        SaveNemeses(player->GetGUID(), *st);
    PushRunTracker(player);
    SendNemesisTraits(player, const_cast<Creature*>(copy), true);   // on its frame at once
    return true;
}

void ClasslessMgr::NemesisSay(Player* player, Creature* copy, std::string const& text, bool emote)
{
    if (!player || !copy || !player->GetSession())
        return;
    WorldPacket data;
    ChatHandler::BuildChatPacket(data, emote ? CHAT_MSG_MONSTER_EMOTE : CHAT_MSG_MONSTER_SAY, LANG_UNIVERSAL,
                                 copy, player, text);
    player->SendDirectMessage(&data);
}

// ---- Swear Vendetta -----------------------------------------------------------
// The stock row's second target looks for a nearby creature through script
// conditions it has none of, so it is cleared; the cooldown comes from the
// realm's config (the client patch draws the default).
void ClasslessMgr::PrepareSwearVendetta()
{
    SpellInfo const* info = sSpellMgr->GetSpellInfo(SWEAR_VENDETTA_SPELL);
    if (!info || info->Effects[EFFECT_0].Effect != SPELL_EFFECT_DUMMY)
    {
        LOG_ERROR("module.classless", "mod-classless-wildcard: spell {} is not the dummy Swear Vendetta is built on; "
                  "Sworn nemeses are unavailable", SWEAR_VENDETTA_SPELL);
        return;
    }
    SpellInfo* editable = const_cast<SpellInfo*>(info);
    editable->Effects[EFFECT_0].TargetB = SpellImplicitTargetInfo(0);
    editable->RecoveryTime = cfg.nemesisSwornCooldownMin * MINUTE * IN_MILLISECONDS;
    // the stock row asks for a target below 20% health (Execute's rule) and
    // one area group: Swear Vendetta asks for neither
    editable->TargetAuraState = 0;
    editable->AreaGroupId = 0;
}

bool ClasslessMgr::CanSwearVendetta(Player* player, Creature* target, std::string* err)
{
    auto fail = [err](char const* text)
    {
        if (err)
            *err = text;
        return false;
    };
    CharState* st = player ? FindState(player) : nullptr;
    if (!st || st->run != uint8(ChallengeId::Nemesis))
        return fail("Swear Vendetta works only on a Nemesis run.");
    if (!target || target->IsPet() || target->IsTotem() || target->IsSummon() || target->GetOwnerGUID()
        || !target->GetSpawnId() || target->IsCritter() || target->IsTrigger())
        return fail("You cannot swear vendetta on that.");
    if (target->GetMap()->IsDungeon())
        return fail("Not in a dungeon or raid.");
    if (target->isElite() || target->isWorldBoss() || target->IsDungeonBoss())
        return fail("Not on an elite or a boss.");
    if (target->GetLevel() < player->GetLevel())   // always: a vendetta is sworn up, never down
        return fail("It must be at least your level.");
    if (st->nemeses.count(target->GetSpawnId()))
        return fail("It is already your nemesis.");
    for (auto const& [spawnId, mark] : st->nemeses)
        if (mark.kind == NEMESIS_SWORN)
            return fail("You have a sworn nemesis already. Slay it first.");
    return true;
}

void ClasslessMgr::SwearVendetta(Player* player, Creature* target)
{
    if (!CanSwearVendetta(player, target, nullptr))
        return;
    CharState& st = GetState(player);
    NemesisMark& mark = st.nemeses[target->GetSpawnId()];
    mark = NemesisMark();
    mark.entry = target->GetEntry();
    mark.kind = NEMESIS_SWORN;
    mark.levels = uint8(cfg.nemesisSwornLevels);
    mark.strengths[0] = NS_BLOODLUST;
    AddNemesisStrength(mark);
    mark.weakness = RollNemesisWeakness();
    SaveNemeses(player->GetGUID(), st);
    CW_DropFight(target, player);   // the original: its fight is with the copy now
    ApplyNemesisTo(target, mark);   // hidden from this Hero from now on
    uint32 const level = NemesisCopyLevel(player, mark);

    // The moment: the Hero's war cry, and the nemesis taking the creature's
    // place where it stands, marked in blood, roaring in its fury. The banner
    // is the addon's (NV).
    player->SendPlaySpellVisual(VENDETTA_SHOUT_KIT);
    uint32 const spawnId = target->GetSpawnId();
    Position const at = target->GetPosition();
    if (Creature* copy = SpawnNemesisCopy(player, spawnId, mark, &at))
    {
        st.nemesisCopies[spawnId] = copy->GetGUID();
        copy->SetFacingToObject(player);
        copy->SendPlaySpellVisual(VENDETTA_MARK_KIT);
        copy->SendPlaySpellVisual(VENDETTA_FURY_KIT);
        copy->HandleEmoteCommand(EMOTE_ONESHOT_ROAR);
        NemesisTaunt(player, copy, mark, NemesisMoment::Sworn);
    }
    PushAddon(player, Acore::StringFormat("NV|{}|{}|{}", target->GetName(), level, NemesisTitle(mark)));
    Msg(player, Acore::StringFormat("You swear vendetta on {}, now a level {} rare elite in a blood fury. "
        "Leave, and it waits for you where it lives.", target->GetName(), level));
    NemesisTick(player);
    PushRunTracker(player);
}

void ClasslessMgr::NemesisTaunt(Player* player, Creature* copy, NemesisMark const& mark, NemesisMoment moment)
{
    if (!player || !copy)
        return;
    uint32 const type = copy->GetCreatureTemplate()->type;
    bool const talks = type == CREATURE_TYPE_HUMANOID || type == CREATURE_TYPE_UNDEAD || type == CREATURE_TYPE_DEMON
                       || type == CREATURE_TYPE_DRAGONKIN || type == CREATURE_TYPE_GIANT;
    bool const sworn = mark.kind == NEMESIS_SWORN;
    static std::vector<char const*> const engageSay = {
        "You came back, {}. I remember you.", "Again? Then I will kill you again.", "I still have your scent, {}." };
    static std::vector<char const*> const engageSworn = {
        "You swore against me, {}. Now you answer for it.", "Your vendetta ends here, {}.",
        "You wanted me. Here I am." };
    static std::vector<char const*> const engageEmote = {
        "remembers you.", "bares its teeth at you, remembering.", "has your scent again." };
    static std::vector<char const*> const gloatSay = {
        "Stay down, {}.", "Again you fall. Again I grow stronger.", "Every time you die, I remember it." };
    static std::vector<char const*> const gloatEmote = { "stands over your body.", "grows stronger from your death." };
    static std::vector<char const*> const deathSay = {
        "You... earned this, {}.", "This is not how it ends...", "Remember... me..." };
    static std::vector<char const*> const deathEmote = { "falls, its hunt over.", "lets out a last cry." };
    static std::vector<char const*> const swornSay = {
        "You swear on my name, {}? Then come and take it.", "So be it, {}. One of us dies.",
        "I accept, {}. Run while you can." };
    static std::vector<char const*> const swornEmote = { "lets out a challenging roar!", "answers your vendetta with a roar!" };
    std::vector<char const*> const* pool = nullptr;
    switch (moment)
    {
        case NemesisMoment::Engage: pool = talks ? (sworn ? &engageSworn : &engageSay) : &engageEmote; break;
        case NemesisMoment::Gloat:  pool = talks ? &gloatSay : &gloatEmote; break;
        case NemesisMoment::Death:  pool = talks ? &deathSay : &deathEmote; break;
        case NemesisMoment::Sworn:  pool = talks ? &swornSay : &swornEmote; break;
    }
    std::string line = (*pool)[urand(0, uint32(pool->size()) - 1)];
    if (std::size_t const at = line.find("{}"); at != std::string::npos)
        line.replace(at, 2, player->GetName());
    NemesisSay(player, copy, line, !talks);
}

bool ClasslessMgr::IsSwornCopy(Creature const* copy, Player* owner)
{
    NemesisMark const* mark = MarkOfCopy(copy, owner);
    return mark && mark->kind == NEMESIS_SWORN;
}

std::string ClasslessMgr::NemesisTitle(NemesisMark const& mark)
{
    if (mark.kind == NEMESIS_SWORN)
        return "Bloodsworn";
    if (mark.kills >= 3)
        return "Thrice-Victorious";
    if (mark.kills == 2)
        return "Twice-Victorious";
    switch (mark.strengths[0])
    {
        case NS_BLOODLUST:  return "the Bloodmad";
        case NS_IRONHIDE:   return "Ironhide";
        case NS_SPELLWARD:  return "Spellbane";
        case NS_VENOMOUS:   return "the Venomous";
        case NS_UNYIELDING: return "the Unyielding";
        case NS_WARBAND:    return "Packleader";
        case NS_RELENTLESS: return "the Relentless";
        default:            return "Hero-Slayer";
    }
}

// ---- Vengeance, trophies, the Nemesis Charm -----------------------------------
void ClasslessMgr::SaveNemesisRun(ObjectGuid guid, CharState const& st)
{
    std::string pending;
    for (uint32 entry : st.nemesisPendingTrophies)
        pending += (pending.empty() ? "" : ",") + std::to_string(entry);
    CharacterDatabase.Execute("REPLACE INTO cw_char_nemesis_run (guid, vengeance, pending) VALUES ({}, {}, '{}')",
                              guid.GetCounter(), st.nemesisVengeance, pending);
}

void ClasslessMgr::SaveNemesisCharm(ObjectGuid guid, CharState const& st)
{
    uint32 const low = guid.GetCounter();
    CharacterDatabase.Execute("DELETE FROM cw_char_nemesis_charm WHERE guid = {}", low);
    for (uint8 s = NS_BLOODLUST; s < NS_COUNT; ++s)
        if (st.charmRanks[s])
            CharacterDatabase.Execute("INSERT INTO cw_char_nemesis_charm (guid, effect, `rank`) VALUES ({}, {}, {})",
                                      low, uint32(s), uint32(st.charmRanks[s]));
}

namespace
{
    // every item in the backpack and the four bags: where trophies and the
    // charm work from, and the only place they can be
    template <typename F>
    void ForEachBagItem(Player* player, F&& visit)
    {
        for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
            if (Item* item = player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
                visit(item);
        for (uint8 bag = INVENTORY_SLOT_BAG_START; bag < INVENTORY_SLOT_BAG_END; ++bag)
            if (Bag* container = player->GetBagByPos(bag))
                for (uint32 slot = 0; slot < container->GetBagSize(); ++slot)
                    if (Item* item = container->GetItemByPos(uint8(slot)))
                        visit(item);
    }

    uint32 CountTrophies(Player* player)
    {
        uint32 n = 0;
        ForEachBagItem(player, [&n](Item* item) { if (ClasslessMgr::IsNemesisTrophy(item->GetEntry())) ++n; });
        return n;
    }

    // An item into the bags, or false when there is no room.
    bool GiveItem(Player* player, uint32 entry)
    {
        ItemPosCountVec dest;
        if (player->CanStoreNewItem(NULL_BAG, NULL_SLOT, dest, entry, 1) != EQUIP_ERR_OK)
            return false;
        if (Item* item = player->StoreNewItem(dest, entry, true))
        {
            player->SendNewItem(item, 1, true, false);
            return true;
        }
        return false;
    }
}

void ClasslessMgr::GrantNemesisTrophy(Player* player, uint32 entry)
{
    CharState* st = FindState(player);
    if (!st || !IsNemesisTrophy(entry))
        return;
    if (CountTrophies(player) < cfg.nemesisTrophyMax && GiveItem(player, entry))
        return;
    st->nemesisPendingTrophies.push_back(entry);
    SaveNemesisRun(player->GetGUID(), *st);
    ItemTemplate const* proto = sObjectMgr->GetItemTemplate(entry);
    Msg(player, Acore::StringFormat("Your {} waits: you carry {} trophies, or your bags are full. Destroy one, or "
        "make room, and it comes to you.", proto ? proto->Name1 : "trophy", cfg.nemesisTrophyMax));
}

namespace
{
    // One effect on or off, as the stat changes Rebirth also uses: never an
    // aura. A percent modifier MULTIPLIES, so taking one off is its inverse.
    void NemesisEffect(Player* player, uint8 strength, float value, bool apply)
    {
        if (value <= 0.0f)
            return;
        auto pct = [player, value, apply](UnitMods mod)
        {
            player->ApplyStatPctModifier(mod, TOTAL_PCT, apply ? value : -100.0f * value / (100.0f + value));
        };
        switch (strength)
        {
            case NS_BLOODLUST:
                for (WeaponAttackType type : { BASE_ATTACK, OFF_ATTACK, RANGED_ATTACK })
                    player->ApplyAttackTimePercentMod(type, value, apply);
                player->ApplyCastTimePercentMod(value, apply);
                break;
            case NS_IRONHIDE:
                pct(UNIT_MOD_ARMOR);
                break;
            case NS_SPELLWARD:
                for (uint32 mod = UNIT_MOD_RESISTANCE_HOLY; mod <= UNIT_MOD_RESISTANCE_ARCANE; ++mod)
                    player->HandleStatFlatModifier(UnitMods(mod), TOTAL_VALUE, value, apply);
                break;
            case NS_UNYIELDING:
                pct(UNIT_MOD_HEALTH);
                break;
            case NS_WARBAND:   // attack power here; spell power in ApplyNemesisFx
                pct(UNIT_MOD_ATTACK_POWER);
                pct(UNIT_MOD_ATTACK_POWER_RANGED);
                break;
            case NS_RELENTLESS:
                for (uint8 i = 0; i < MAX_STATS; ++i)
                    pct(UnitMods(UNIT_MOD_STAT_START + i));
                break;
            default:   // crit: as rating, worked out against the level in ApplyNemesisFx
                break;
        }
    }
}

void ClasslessMgr::ApplyNemesisFx(Player* player)
{
    CharState* st = player ? FindState(player) : nullptr;
    if (!st || st->exempt || !player->IsInWorld())
        return;
    bool const onRun = st->run == uint8(ChallengeId::Nemesis);

    // a trophy waiting for room comes when there is some
    bool claimed = false;
    while (onRun && !st->nemesisPendingTrophies.empty() && CountTrophies(player) < cfg.nemesisTrophyMax
           && GiveItem(player, st->nemesisPendingTrophies.front()))
    {
        st->nemesisPendingTrophies.erase(st->nemesisPendingTrophies.begin());
        claimed = true;
    }
    if (claimed)
        SaveNemesisRun(player->GetGUID(), *st);

    // the charm exists while it has a rank, and is put back if it is missing
    bool ranked = false;
    for (uint8 s = NS_BLOODLUST; s < NS_COUNT; ++s)
        ranked = ranked || st->charmRanks[s] > 0;
    if (ranked && !st->nemesisCharmMailed && !player->HasItemCount(NEMESIS_CHARM, 1, true))
    {
        // one waiting in the mailbox is the charm: it is not made twice
        if (CharacterDatabase.Query("SELECT 1 FROM mail_items mi JOIN item_instance ii ON ii.guid = mi.item_guid "
                                    "WHERE mi.receiver = {} AND ii.itemEntry = {} LIMIT 1",
                                    player->GetGUID().GetCounter(), NEMESIS_CHARM))
            st->nemesisCharmMailed = true;
        else if (!GiveItem(player, NEMESIS_CHARM))
        {
            st->nemesisCharmMailed = true;
            CharacterDatabaseTransaction trans = CharacterDatabase.BeginTransaction();
            if (Item* charm = Item::CreateItem(NEMESIS_CHARM, 1, player))
            {
                charm->SaveToDB(trans);
                MailDraft("Nemesis Charm", "Your bags were full. Your Nemesis Charm works from your bags: take it from this mail.")
                    .AddItem(charm)
                    .SendMailTo(trans, player, MailSender(player, MAIL_STATIONERY_GM), MAIL_CHECK_MASK_COPIED);
            }
            CharacterDatabase.CommitTransaction(trans);
        }
    }

    float stars[NS_COUNT] = {};
    bool charmHeld = false;
    ForEachBagItem(player, [&](Item* item)
    {
        uint32 const entry = item->GetEntry();
        if (IsNemesisTrophy(entry) && onRun)
            stars[TrophyStrength(entry)] += float(TrophyStars(entry));   // trophies stack on the run
        else if (entry == NEMESIS_CHARM)
            charmHeld = true;
    });
    if (charmHeld)
        for (uint8 s = NS_BLOODLUST; s < NS_COUNT; ++s)
            stars[s] += float(st->charmRanks[s]);

    for (uint8 s = NS_BLOODLUST; s < NS_COUNT; ++s)
    {
        float const want = stars[s] * cfg.nemesisStar[s];
        float& had = st->nemesisFxApplied[s];
        if (want == had)
            continue;
        NemesisEffect(player, s, had, false);
        NemesisEffect(player, s, want, true);
        had = want;
    }

    // crit as rating, so a fraction of a percent works: what that percent
    // takes at this level, re-worked when the level moves
    float const perPoint = player->GetRatingMultiplier(CR_CRIT_MELEE);
    int32 const rating = perPoint > 0.0f ? int32(st->nemesisFxApplied[NS_VENOMOUS] / perPoint + 0.5f) : 0;
    if (rating != st->nemesisCritRatingApplied)
    {
        for (CombatRating cr : { CR_CRIT_MELEE, CR_CRIT_RANGED, CR_CRIT_SPELL })
        {
            if (st->nemesisCritRatingApplied)
                player->ApplyRatingMod(cr, st->nemesisCritRatingApplied, false);
            if (rating)
                player->ApplyRatingMod(cr, rating, true);
        }
        st->nemesisCritRatingApplied = rating;
    }

    // spell power, as a share of the Hero's own (its weakest school, without
    // this bonus), worked out again as that moves
    int32 own = std::numeric_limits<int32>::max();
    for (uint8 school = SPELL_SCHOOL_HOLY; school < MAX_SPELL_SCHOOL; ++school)
        own = std::min(own, player->SpellBaseDamageBonusDone(SpellSchoolMask(1 << school)));
    own -= st->nemesisSpellPowerApplied;
    int32 const power = own > 0 ? int32(float(own) * st->nemesisFxApplied[NS_WARBAND] / 100.0f + 0.5f) : 0;
    if (power != st->nemesisSpellPowerApplied)
    {
        player->ApplySpellPowerBonus(power - st->nemesisSpellPowerApplied, true);
        st->nemesisSpellPowerApplied = power;
    }
}

void ClasslessMgr::EndNemesisTrophies(Player* player, bool finished)
{
    CharState* st = FindState(player);
    if (!st)
        return;
    if (finished)
    {
        // each effect takes the stars of its best trophy, up to rank 5
        uint8 best[NS_COUNT] = {};
        ForEachBagItem(player, [&best](Item* item)
        {
            if (IsNemesisTrophy(item->GetEntry()))
                best[TrophyStrength(item->GetEntry())] = std::max(best[TrophyStrength(item->GetEntry())],
                                                                  TrophyStars(item->GetEntry()));
        });
        std::string gained;
        for (uint8 s = NS_BLOODLUST; s < NS_COUNT; ++s)
            if (best[s])
            {
                uint8 const before = st->charmRanks[s];
                st->charmRanks[s] = uint8(std::min<uint32>(uint32(before) + best[s], NEMESIS_CHARM_MAX_RANK));
                if (st->charmRanks[s] != before)
                    gained += Acore::StringFormat("{}{} {} to {}", gained.empty() ? "" : ", ",
                        NemesisStrengthName(s), uint32(before), uint32(st->charmRanks[s]));
            }
        SaveNemesisCharm(player->GetGUID(), *st);
        if (!gained.empty())
            Msg(player, Acore::StringFormat("|cffffd100Your trophies merge into your Nemesis Charm.|r {}.", gained));
    }
    for (uint32 entry = NEMESIS_TROPHY_FIRST; entry <= NEMESIS_TROPHY_LAST; ++entry)
        if (uint32 const held = player->GetItemCount(entry, true))
            player->DestroyItemCount(entry, held, true);
    st->nemesisPendingTrophies.clear();
    st->nemesisVengeance = 0;
    SaveNemesisRun(player->GetGUID(), *st);
    PushNemesisCharm(player);
}

void ClasslessMgr::PushNemesisList(Player* player)
{
    CharState* st = player ? FindState(player) : nullptr;
    if (!st || !player->GetSession())
        return;
    std::vector<std::string> lines;
    for (auto& [spawnId, mark] : st->nemeses)
    {
        CreatureTemplate const* tmpl = sObjectMgr->GetCreatureTemplate(mark.entry);
        std::string strengths = "?";
        if (mark.learned & NEMESIS_LEARNED_STRENGTHS)
        {
            strengths.clear();
            for (uint8 s : mark.strengths)
                if (s != NS_NONE)
                    strengths += (strengths.empty() ? "" : "/") + std::string(NemesisStrengthName(s));
        }
        std::string const weakness = (mark.learned & NEMESIS_LEARNED_WEAKNESS) ? NemesisWeaknessName(mark.weakness) : "?";
        // where it lives, as the world map draws it: its zone's name and the
        // spot on that zone's map in percent (0 0 when it has no zone map).
        // The zone is read from the Hero's own map, never another's: that
        // would load another map's terrain from this one's thread. Until the
        // Hero has been on its map, it has no zone in the list.
        std::string zoneName;
        float x = 0.0f, y = 0.0f;
        CreatureData const* data = sObjectMgr->GetCreatureData(spawnId);
        if (data && !mark.zone && data->mapid == player->GetMapId())
            mark.zone = player->GetMap()->GetZoneId(PHASEMASK_NORMAL, data->posX, data->posY, data->posZ);
        if (data && mark.zone)
        {
            if (AreaTableEntry const* area = sAreaTableStore.LookupEntry(mark.zone))
                zoneName = area->area_name[0];
            float mx = data->posX, my = data->posY;
            Map2ZoneCoordinates(mx, my, mark.zone);
            if (mx >= 0.0f && mx <= 100.0f && my >= 0.0f && my <= 100.0f)   // unmoved: no zone map
            {
                x = mx;
                y = my;
            }
        }
        lines.push_back(Acore::StringFormat("NL|{}|{}|{}|{}|{}|{}|{}|{:.1f}|{:.1f}",
            tmpl ? tmpl->Name : "Unknown", NemesisTitle(mark), mark.kind == NEMESIS_SWORN ? "Sworn" : "Marked",
            uint32(NemesisCopyLevel(player, mark) > player->GetLevel() ? NemesisCopyLevel(player, mark) - player->GetLevel() : 0),
            strengths, weakness, zoneName, x, y));
    }
    std::string joined;
    for (std::string const& line : lines)
        joined += line + "\n";
    if (joined == st->nemesisListSent)
        return;
    st->nemesisListSent = joined;
    PushAddon(player, "NLB|");
    for (std::string const& line : lines)
        PushAddon(player, line);
    PushAddon(player, "NLE|");
}

void ClasslessMgr::PushNemesisCharm(Player* player)
{
    CharState* st = player ? FindState(player) : nullptr;
    if (!st || !player->GetSession())
        return;
    std::string values, ranks;
    for (uint8 s = NS_BLOODLUST; s < NS_COUNT; ++s)
    {
        values += Acore::StringFormat("{}{:.2f}", values.empty() ? "" : ",", cfg.nemesisStar[s]);
        ranks += Acore::StringFormat("{}{}", ranks.empty() ? "" : ",", uint32(st->charmRanks[s]));
    }
    PushAddon(player, Acore::StringFormat("NT|{}|{}|{}", values, ranks, cfg.nemesisTrophyMax));
    // NX: the trait numbers, for its buffs' and debuff's tooltips
    PushAddon(player, Acore::StringFormat("NX|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}",
        cfg.nemesisBloodlustPct, cfg.nemesisIronhidePct, cfg.nemesisSpellwardPct, cfg.nemesisVenomousPct,
        cfg.nemesisVenomousSeconds, cfg.nemesisUnyieldingPct, cfg.nemesisUnyieldingBelowPct, cfg.nemesisWarbandCount,
        cfg.nemesisRelentlessPct, cfg.nemesisWeakSchoolPct, cfg.nemesisBrittlePct, cfg.nemesisBrittleSeconds,
        cfg.nemesisCowardlyPct, cfg.nemesisCowardlyFleePct, cfg.nemesisCowardlyFleeSeconds));
}

void ClasslessMgr::DespawnNemesisCopies(Player* player)
{
    CharState* st = player ? FindState(player) : nullptr;
    if (!st)
        return;
    for (auto const& [spawnId, guid] : st->nemesisCopies)
        if (Creature* copy = player->IsInWorld() ? ObjectAccessor::GetCreature(*player, guid) : nullptr)
            copy->DespawnOrUnsummon();
    st->nemesisCopies.clear();
}

// The arrow over a nemesis and its "Nemesis" debuff, as an aura update to its
// Hero's client alone, laid out as AuraApplication::BuildUpdatePacket does.
// Sent with every rule tick while it is in sight, which also puts it back
// after the creature has left and re-entered the Hero's view.
void ClasslessMgr::SendNemesisTraits(Player* player, Creature* copy, bool on)
{
    if (!player || !copy || !player->GetSession())
        return;
    NemesisMark const* mark = on ? MarkOfCopy(copy, player) : nullptr;
    auto send = [&](uint8 slot, uint32 spell, bool positive)
    {
        WorldPacket data(SMSG_AURA_UPDATE);
        data << copy->GetPackGUID();
        data << uint8(slot);
        data << uint32(spell);
        if (spell)
        {
            // its own, with no timer: AFLAG_CASTER says the caster is the unit
            data << uint8(AFLAG_EFF_INDEX_0 | AFLAG_CASTER | (positive ? AFLAG_POSITIVE : AFLAG_NEGATIVE));
            data << uint8(copy->GetLevel());
            data << uint8(1);
        }
        player->SendDirectMessage(&data);
    };
    // strengths, once learned, one slot each
    for (uint8 i = 0; i < NEMESIS_MAX_STRENGTHS; ++i)
    {
        uint8 const s = mark && (mark->learned & NEMESIS_LEARNED_STRENGTHS) ? mark->strengths[i] : uint8(NS_NONE);
        send(uint8(NEMESIS_WEAKNESS_SLOT + 1 + i), s > NS_NONE && s < NS_COUNT ? NEMESIS_STRENGTH_SPELLS[s - 1] : 0, true);
    }
    // the weakness, or that it has one still to find
    uint32 weakness = 0;
    if (mark && mark->weakness > NW_NONE && mark->weakness < NW_COUNT)
        weakness = (mark->learned & NEMESIS_LEARNED_WEAKNESS) ? NEMESIS_WEAKNESS_SPELLS[mark->weakness - 1]
                                                               : NEMESIS_HIDDEN_WEAKNESS_SPELL;
    send(NEMESIS_WEAKNESS_SLOT, weakness, false);
}

void ClasslessMgr::SendNemesisMark(Player* player, Creature* creature, bool on)
{
    if (!player || !creature || !player->GetSession())
        return;
    WorldPacket data(SMSG_AURA_UPDATE);
    data << creature->GetPackGUID();
    data << uint8(NEMESIS_MARK_SLOT);
    if (!on)
        data << uint32(0);
    else
    {
        data << uint32(NEMESIS_TRACK_SPELL);
        data << uint8(AFLAG_EFF_INDEX_0 | AFLAG_NEGATIVE | AFLAG_DURATION);
        data << uint8(player->GetLevel());
        data << uint8(1);
        data << player->GetPackGUID();   // no AFLAG_CASTER: the caster's guid follows
        data << uint32(NEMESIS_MARK_MS) << uint32(NEMESIS_MARK_MS);
    }
    player->SendDirectMessage(&data);
}

// A nemesis is the one creature that killed the Hero, held by its spawn id so
// it is the same creature after it respawns. Something without a spawn of its
// own (a pet, a totem, a summon) cannot be one. Nor can a dungeon or raid
// creature, or one that is already elite or a boss: those deaths are the
// content working as meant, not a creature that got the better of the Hero.
// A death takes nothing: the nemesis is the cost. Killed again by their own
// copy of it, the Hero has died to the same nemesis again, and it grows.
std::string ClasslessMgr::MarkNemesis(Player* player, Creature* killer)
{
    if (!killer)
        return "";
    CharState& st = GetState(player);

    uint32 copyOf = 0;
    if (NemesisCopyOwner(killer, &copyOf) == player->GetGUID())
    {
        auto itr = st.nemeses.find(copyOf);
        if (itr == st.nemeses.end())
            return "";
        if (itr->second.kills < 255)
            ++itr->second.kills;
        uint8 const before = itr->second.StrengthCount();
        AddNemesisStrength(itr->second);
        SaveNemeses(player->GetGUID(), st);
        ResyncNemesisCopy(player, killer, itr->second);
        NemesisTaunt(player, killer, itr->second, NemesisMoment::Gloat);
        PushNemesisGuids(player);   // its title can change with the kill
        PushRunTracker(player);
        return itr->second.StrengthCount() > before
            ? Acore::StringFormat("{} has beaten you again. It grows, and it is stronger.", killer->GetName())
            : Acore::StringFormat("{} has beaten you again, and grows.", killer->GetName());
    }

    if (killer->IsPet() || killer->IsTotem() || killer->GetOwnerGUID() || !killer->GetSpawnId())
        return "";
    if (killer->GetMap()->IsDungeon())
        return "Deaths in dungeons and raids make no nemesis.";
    if (killer->isElite() || killer->isWorldBoss() || killer->IsDungeonBoss())
        return "Elites and bosses make no nemesis.";

    bool const fresh = !st.nemeses.count(killer->GetSpawnId());
    NemesisMark& mark = st.nemeses[killer->GetSpawnId()];
    mark.entry = killer->GetEntry();
    if (fresh)
    {
        mark.kind = NEMESIS_MARKED;
        mark.levels = uint8(cfg.nemesisMarkedLevels);
        AddNemesisStrength(mark);
        mark.weakness = RollNemesisWeakness();
    }
    else
        AddNemesisStrength(mark);
    if (mark.kills < 255)
        ++mark.kills;
    PushRunTracker(player);
    SaveNemeses(player->GetGUID(), st);
    ApplyNemesisTo(killer, mark);   // the original is hidden from this Hero from now on
    uint32 const level = NemesisCopyLevel(player, mark);
    if (!fresh)
        return Acore::StringFormat("{} has beaten you again, and grows.", killer->GetName());
    return Acore::StringFormat("{} is your nemesis now. It waits for you where it lives, a level {} rare elite.",
                               killer->GetName(), level);
}

bool ClasslessMgr::ApplyNemesis(Player* player, Creature* creature)
{
    // a nemesis's original, or the Hero's own copy of one: never another
    // challenge's creature (Legion does not call for it)
    return IsNemesisOriginalOf(player, creature) || NemesisCopyOwner(creature) == player->GetGUID();
}

void ClasslessMgr::NemesisSlain(Player* player, Creature* creature)
{
    CharState* st = player ? FindState(player) : nullptr;
    uint32 spawnId = 0;
    if (!st || st->run != uint8(ChallengeId::Nemesis) || !creature
        || NemesisCopyOwner(creature, &spawnId) != player->GetGUID())
        return;
    auto itr = st->nemeses.find(spawnId);
    if (itr == st->nemeses.end())
        return;
    // a mark from before a death stopped taking experience gives its back
    uint32 const back = itr->second.stolen;
    bool const sworn = itr->second.kind == NEMESIS_SWORN;
    uint8 const strengthsHeld = itr->second.StrengthCount();
    // its trophy's effect: one of its strengths, at random (they fill the
    // slots in order, so the first strengthsHeld are the ones it has)
    uint8 const trophyStrength = strengthsHeld ? itr->second.strengths[urand(0, strengthsHeld - 1)] : uint8(NS_NONE);
    NemesisTaunt(player, creature, itr->second, NemesisMoment::Death);
    st->nemeses.erase(itr);
    st->nemesisCopies.erase(spawnId);
    SaveNemeses(player->GetGUID(), *st);
    ClearNemesisTrack(player, spawnId);
    creature->RemoveAurasDueToSpell(NEMESIS_TRACK_SPELL, player->GetGUID());
    SendNemesisMark(player, creature, false);
    SendNemesisTraits(player, creature, false);
    PushNemesisGuids(player);
    // Vengeance: its level, half again for a Sworn one
    uint32 const vengeance = uint32(creature->GetLevel()) * (sworn ? cfg.nemesisSwornVengeancePct : 100) / 100;
    st->nemesisVengeance += vengeance;
    SaveNemesisRun(player->GetGUID(), *st);

    // the kill pays on top of itself: a share of the Hero's current level
    // (none at the cap, where experience is not paid)
    uint32 bonus = 0;
    if (player->GetLevel() < sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL))
        bonus = uint32(uint64(player->GetUInt32Value(PLAYER_NEXT_LEVEL_XP))
                       * (sworn ? cfg.nemesisSwornBonusXpPct : cfg.nemesisMarkedBonusXpPct) / 100);
    if (back + bonus)
        player->GiveXP(back + bonus, nullptr);

    // the moment itself: the body bursts, the Hero glows, the addon's banner
    creature->SendPlaySpellVisual(NEMESIS_SLAIN_KIT);
    player->SendPlaySpellVisual(NEMESIS_TRIUMPH_KIT);
    // its trophy: the effect of one of its strengths, a star for each strength
    // it had and one more for a Sworn nemesis, up to three
    uint8 const stars = uint8(std::min<uint32>(uint32(strengthsHeld) + (sworn ? 1 : 0), 3));
    uint32 const trophy = trophyStrength ? NEMESIS_TROPHY_FIRST + (trophyStrength - 1) * 3 + (std::max<uint8>(stars, 1) - 1) : 0;
    if (trophy)
        GrantNemesisTrophy(player, trophy);
    PushAddon(player, Acore::StringFormat("NK|{}|{}|{}|{}|{}|{}|{}", creature->GetName(), back, bonus, vengeance,
        st->nemesisVengeance, cfg.nemesisVengeanceToFinish, trophy));

    if (back)
        Msg(player, Acore::StringFormat("|cff00ff00Your nemesis is dead.|r {} falls. The {} experience it took comes "
            "back to you, and {} more for the kill.", creature->GetName(), back, bonus));
    else
        Msg(player, Acore::StringFormat("|cff00ff00Your nemesis is dead.|r {} falls, and the kill is worth {} more "
            "experience.", creature->GetName(), bonus));
    Msg(player, Acore::StringFormat("Vengeance |cffffd100+{}|r: {} of {}.", vengeance, st->nemesisVengeance,
        cfg.nemesisVengeanceToFinish));
    PushRunTracker(player);

    // At the cap already, the Vengeance that reaches the mark finishes the run.
    if (player->GetLevel() >= sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL) && RunGoalMet(*st))
        EndRun(player, true);
}

// Nemesis and Dealt Hand had a life count until they went to unlimited lives
// (2026-10-11). A run started before that was saved with its count, and the
// count alone decides how a death is handled, so its last life would still
// have ended a run that can no longer end that way. It is carried over: the
// deaths so far become the run's death count, which is what the record and
// the Unbroken title read, and an extra life spent on the run comes back for
// the next one, or as its shards when one is already waiting. Nothing is
// saved here, and every login starts again from the saved row, so this gives
// the same answer until the next save writes it.
void ClasslessMgr::CarryRunToUnlimitedLives(CharState& st)
{
    Challenge const* ch = GetChallenge(st.run);
    if (!ch || ch->lives != UNLIMITED_LIVES || st.livesMax == UNLIMITED_LIVES)
        return;
    uint8 const oldLives = st.run == uint8(ChallengeId::Nemesis) ? 5 : 3;   // what each started with
    if (st.livesMax > oldLives)
    {
        if (st.extraLife)
            st.shards += EXTRA_LIFE_SHARDS;
        else
            st.extraLife = 1;
    }
    st.runData = st.livesMax > st.lives ? uint32(st.livesMax - st.lives) : 0;
    st.lives = UNLIMITED_LIVES;
    st.livesMax = UNLIMITED_LIVES;
}

bool ClasslessMgr::RunGoalMet(CharState const& st) const
{
    if (st.run == uint8(ChallengeId::Nemesis))
        return st.nemesisVengeance >= cfg.nemesisVengeanceToFinish;
    return true;
}

void ClasslessMgr::ForgetCreature(ObjectGuid guid)
{
    _nemesisApplied.erase(guid);
}

// Every rule tick on a Nemesis run. The Hero's copy of each nemesis is there
// while they are near where it lives and gone when they leave, kept at their
// level plus its offset, wearing their passive stalked aura (the minimap dot)
// and the arrow sent to them alone. An original that has picked a fight with
// its Hero, whom it cannot be seen by, is made to drop it.
void ClasslessMgr::NemesisTick(Player* player)
{
    CharState* st = FindState(player);
    if (!st || st->run != uint8(ChallengeId::Nemesis) || !player->IsInWorld())
        return;

    if (!player->HasSpell(SWEAR_VENDETTA_SPELL) && sSpellMgr->GetSpellInfo(SWEAR_VENDETTA_SPELL))
    {
        GrantGuard guard(_applyingGrant);
        player->learnSpell(SWEAR_VENDETTA_SPELL);
    }
    PushNemesisList(player);   // sent only when it changed: a zone found on arrival, a trait learned

    if (st->nemesisOldXp)
    {
        uint32 const back = st->nemesisOldXp;
        st->nemesisOldXp = 0;
        SaveNemeses(player->GetGUID(), *st);   // and the old rows go
        player->GiveXP(back, nullptr);
        Msg(player, Acore::StringFormat("Your old nemesis marks are lifted, and the {} experience they took "
            "comes back to you.", back));
        PushRunTracker(player);
    }

    float const sight = player->GetVisibilityRange();
    auto& spawns = player->GetMap()->GetCreatureBySpawnIdStore();
    for (auto const& [spawnId, mark] : st->nemeses)
    {
        // the original never fights its Hero
        auto range = spawns.equal_range(spawnId);
        for (auto itr = range.first; itr != range.second; ++itr)
            CW_DropFight(itr->second, player);

        Creature* copy = nullptr;
        if (auto have = st->nemesisCopies.find(spawnId); have != st->nemesisCopies.end())
        {
            copy = ObjectAccessor::GetCreature(*player, have->second);
            if (!copy || !copy->IsAlive())
            {
                if (copy)
                    copy->DespawnOrUnsummon();
                st->nemesisCopies.erase(have);
                copy = nullptr;
            }
            else if (!player->IsWithinDist(copy, sight + 30.0f))
            {
                copy->DespawnOrUnsummon();   // the Hero has gone: it waits where it lives
                st->nemesisCopies.erase(have);
                copy = nullptr;
            }
        }
        if (!copy)
        {
            CreatureData const* data = sObjectMgr->GetCreatureData(spawnId);
            if (!player->IsAlive() || !data || data->mapid != player->GetMapId()
                || player->GetDistance(data->posX, data->posY, data->posZ) > sight)
                continue;
            copy = SpawnNemesisCopy(player, spawnId, mark);
            if (!copy)
                continue;
            st->nemesisCopies[spawnId] = copy->GetGUID();
        }
        else
        {
            ResyncNemesisCopy(player, copy, mark);
            // Relentless: out of combat it heals fast (five seconds' worth a tick)
            if (mark.Has(NS_RELENTLESS) && copy->IsAlive() && !copy->IsInCombat()
                && copy->GetHealth() < copy->GetMaxHealth())
                copy->ModifyHealth(int32(copy->CountPctFromMaxHealth(int32(cfg.nemesisRelentlessPct * 5))));
        }

        if (!_nemesisTrackReady || !copy->IsAlive())
            continue;
        SendNemesisMark(player, copy, true);
        SendNemesisTraits(player, copy, true);
        // NEMESIS_MARK_MS per refresh, so a Hero who walks away leaves no mark behind
        if (Aura* aura = copy->GetAura(NEMESIS_TRACK_SPELL, player->GetGUID()))
            aura->RefreshDuration();
        else if (Aura* added = player->AddAura(NEMESIS_TRACK_SPELL, copy))
        {
            added->SetMaxDuration(NEMESIS_MARK_MS);
            added->RefreshDuration();
            copy->ForceValuesUpdateAtIndex(UNIT_DYNAMIC_FLAGS);
        }
    }
    PushNemesisGuids(player);
}

// The client draws the elite dragon from a creature's kind, which it keeps per
// kind, so a nemesis cannot be made elite there without every creature of its
// kind looking elite too. The addon gives the border to these creatures alone,
// by GUID, in the form UnitGUID returns.
void ClasslessMgr::PushNemesisGuids(Player* player)
{
    CharState* st = FindState(player);
    if (!st || !player->IsInWorld() || !player->GetSession())
        return;
    std::string list;
    if (st->run == uint8(ChallengeId::Nemesis))
    {
        // "0xGUID=title", the title for the target frame and the tooltip
        for (auto const& [spawnId, guid] : st->nemesisCopies)
            if (Creature* copy = ObjectAccessor::GetCreature(*player, guid))
            {
                auto const mark = st->nemeses.find(spawnId);
                if (copy->IsAlive() && mark != st->nemeses.end() && list.size() < 200)
                    list += Acore::StringFormat("{}0x{:016X}={}", list.empty() ? "" : ",", guid.GetRawValue(),
                                                NemesisTitle(mark->second));
            }
    }
    if (list == st->nemesisGuidsSent)
        return;
    st->nemesisGuidsSent = list;
    PushAddon(player, "NG|" + list);
}

std::vector<std::string> ClasslessMgr::NemesisReport(Player* player)
{
    std::vector<std::string> out;
    CharState* st = FindState(player);
    if (!st || st->run != uint8(ChallengeId::Nemesis))
    {
        out.push_back("You are not on a Nemesis run.");
        return out;
    }
    out.push_back(Acore::StringFormat("Nemeses: {}. Minimap mark spell {}: {}.", st->nemeses.size(),
        NEMESIS_TRACK_SPELL, _nemesisTrackReady ? "ready" : "NOT READY, see the server log"));
    float const sight = player->GetVisibilityRange();
    for (auto const& [spawnId, mark] : st->nemeses)
    {
        CreatureTemplate const* tmpl = sObjectMgr->GetCreatureTemplate(mark.entry);
        std::string const name = tmpl ? tmpl->Name : "Unknown";
        out.push_back(Acore::StringFormat("{} (spawn {}): +{} levels over you, {} deaths.",
            name, spawnId, uint32(mark.levels), uint32(mark.kills)));
        if (auto have = st->nemesisCopies.find(spawnId); have != st->nemesisCopies.end())
            if (Creature* copy = ObjectAccessor::GetCreature(*player, have->second))
                out.push_back(Acore::StringFormat("  Your copy: {} {:.0f} yd, level {}, size {:.2f}, health {}/{}, "
                    "mark aura {}, tracking flag {}, {}.",
                    copy->IsAlive() ? "alive," : "dead,", player->GetDistance(copy), uint32(copy->GetLevel()),
                    copy->GetObjectScale(), copy->GetHealth(), copy->GetMaxHealth(),
                    copy->HasAura(NEMESIS_TRACK_SPELL, player->GetGUID()) ? "yes" : "no",
                    copy->HasDynamicFlag(UNIT_DYNFLAG_TRACK_UNIT) ? "set" : "not set",
                    copy->IsInCombat() ? "in combat" : "not in combat"));
        CreatureData const* data = sObjectMgr->GetCreatureData(spawnId);
        if (data && data->mapid != player->GetMapId())
        {
            out.push_back("  On another map.");
            continue;
        }
        auto range = player->GetMap()->GetCreatureBySpawnIdStore().equal_range(spawnId);
        if (range.first == range.second)
        {
            out.push_back(data ? Acore::StringFormat("  Not loaded here; it spawns {:.0f} yards away.",
                                                     player->GetDistance(data->posX, data->posY, data->posZ))
                               : std::string("  No such spawn in the world database."));
            continue;
        }
        for (auto itr = range.first; itr != range.second; ++itr)
        {
            Creature* c = itr->second;
            out.push_back(Acore::StringFormat("  The original (hidden from you): {} {:.0f} yd ({}), level {}.",
                c->IsAlive() ? "alive," : "dead,", player->GetDistance(c),
                player->IsWithinDist(c, sight) ? "in sight" : "out of sight", uint32(c->GetLevel())));
        }
    }
    return out;
}

void ClasslessMgr::ClearNemesisTrack(Player* player, uint32 spawnId)
{
    if (!player->IsInWorld())
        return;
    auto range = player->GetMap()->GetCreatureBySpawnIdStore().equal_range(spawnId);
    for (auto itr = range.first; itr != range.second; ++itr)
        RefreshChallengeView(itr->second);   // drawn for its Hero again
    if (CharState* st = FindState(player))
        if (auto have = st->nemesisCopies.find(spawnId); have != st->nemesisCopies.end())
        {
            if (Creature* copy = ObjectAccessor::GetCreature(*player, have->second))
                if (copy->IsAlive())
                    copy->DespawnOrUnsummon();
            st->nemesisCopies.erase(have);
        }
}

// ---- the hunter ------------------------------------------------------------
void ClasslessMgr::HunterTick(Player* player, uint32 diffMs)
{
    CharState* st = player ? FindState(player) : nullptr;
    if (!st || st->run != uint8(ChallengeId::Pursued) || !player->IsAlive())
        return;
    // a hunter already out keeps its home where the Hero is, so it never
    // evades back to the spot it was born on
    if (st->hunterGuid)
    {
        if (Creature* hunter = ObjectAccessor::GetCreature(*player, st->hunterGuid))
        {
            if (hunter->IsAlive())
            {
                hunter->SetHomePosition(player->GetPosition());
                if (!hunter->IsInCombat() && hunter->AI())
                    hunter->AI()->AttackStart(player);
                return;
            }
        }
        // gone without the Hero's kill (another hand, or left behind on
        // another map): the clock starts over rather than sending one at once
        st->hunterGuid.Clear();
        st->runData = NextHunterIn();
        st->hunterTimerMs = 0;
        return;
    }
    if (st->runData)
    {
        // played time only: this runs while the Hero is in the world and alive
        st->hunterTimerMs += diffMs;
        uint32 const seconds = st->hunterTimerMs / IN_MILLISECONDS;
        st->hunterTimerMs -= seconds * IN_MILLISECONDS;
        st->runData = st->runData > seconds ? st->runData - seconds : 0;
        if (st->runData)
            return;
    }
    // due: SpawnHunter waits out battlegrounds and arenas, so this retries
    SpawnHunter(player);
}

void ClasslessMgr::SpawnHunter(Player* player)
{
    CharState& st = GetState(player);
    if (!player->IsInWorld() || !player->IsAlive() || player->InBattleground() || player->InArena())
        return;
    DespawnHunter(player);
    Position const pos = player->GetNearPosition(8.0f, frand(0.0f, 2.0f * float(M_PI)));
    TempSummon* hunter = player->SummonCreature(HUNTER_ENTRY, pos, TEMPSUMMON_CORPSE_TIMED_DESPAWN, 30 * IN_MILLISECONDS);
    if (!hunter)
        return;
    hunter->SetFaction(14);
    CW_ReLevelCreature(hunter, uint8(std::min<uint32>(player->GetLevel() + 2, NEMESIS_LEVEL_CAP)), CREATURE_ELITE_RAREELITE);
    hunter->SetReactState(REACT_AGGRESSIVE);
    hunter->SetHomePosition(player->GetPosition());
    if (hunter->AI())
        hunter->AI()->AttackStart(player);
    st.hunterGuid = hunter->GetGUID();
    Msg(player, "|cffff4444A hunter has found you.|r");
    PushRunTracker(player);
}

void ClasslessMgr::DespawnHunter(Player* player)
{
    CharState* st = player ? FindState(player) : nullptr;
    if (!st || !st->hunterGuid)
        return;
    if (Creature* hunter = ObjectAccessor::GetCreature(*player, st->hunterGuid))
        hunter->DespawnOrUnsummon();
    st->hunterGuid.Clear();
}

void ClasslessMgr::HunterSlain(Player* player, Creature* creature)
{
    CharState* st = player ? FindState(player) : nullptr;
    if (!st || st->run != uint8(ChallengeId::Pursued) || !creature || creature->GetEntry() != HUNTER_ENTRY)
        return;
    st->hunterGuid.Clear();
    st->runData = NextHunterIn();
    st->hunterTimerMs = 0;
    SaveState(player);
    // Nothing on top of the kill itself: an elite two levels up pays its own
    // XP and loot, and anything more would be a thumb on one path's scale.
    Msg(player, "|cff00ff00The hunter is dead.|r Another will find you within 15 to 30 minutes.");
    PushRunTracker(player);
}

// Price in COPPER so the cost reads as silver in the early game and only grows
// into gold near the level cap. which 1 (talent-only scroll) is half.
uint32 ClasslessMgr::ScrollBuyCost(uint8 level) const
{
    return cfg.wcScrollBuyBaseCopper + cfg.wcScrollBuyPerLevelCopper * uint32(level);
}

// "1g 20s 5c", trimming empty leading units.
static std::string CopperToText(uint32 copper)
{
    uint32 g = copper / GOLD;
    uint32 s = (copper % GOLD) / SILVER;
    uint32 c = copper % SILVER;
    std::string out;
    if (g) out += Acore::StringFormat("{}g", g);
    if (s) out += Acore::StringFormat("{}{}s", out.empty() ? "" : " ", s);
    if (c || out.empty()) out += Acore::StringFormat("{}{}c", out.empty() ? "" : " ", c);
    return out;
}

bool ClasslessMgr::BuyScroll(Player* player, std::string* err)
{
    if (!cfg.wcScrollBuyEnable)
    {
        if (err) *err = "Buying scrolls is disabled on this realm.";
        return false;
    }
    // Below the free-reroll level every reroll is free, so scrolls are pointless
    // there -- don't let players waste coin on them yet.
    if (player->GetLevel() < cfg.wcFreeRerollLevel)
    {
        if (err) *err = Acore::StringFormat("Rerolls are free below level {}, so you do not need scrolls yet.", cfg.wcFreeRerollLevel);
        return false;
    }

    // one scroll, good for abilities AND talents alike
    uint32 costCopper = ScrollBuyCost(player->GetLevel());
    if (!player->HasEnoughMoney(int32(costCopper)))
    {
        if (err) *err = Acore::StringFormat("A Reroll Scroll costs {}.", CopperToText(costCopper));
        return false;
    }

    // Add the item first so a full bag fails before the player is charged.
    if (!player->AddItem(cfg.wcScrollItemId, 1))
    {
        if (err) *err = "Your bags are full.";
        return false;
    }
    player->ModifyMoney(-int32(costCopper));

    Msg(player, Acore::StringFormat("Purchased a |cff0070ddReroll Scroll|r for |cffffd100{}|r.",
        CopperToText(costCopper)));
    return true;
}

AbilityEntry const* ClasslessMgr::GetAbility(uint32 firstSpellId) const
{
    auto itr = _abilities.find(firstSpellId);
    return itr != _abilities.end() ? &itr->second : nullptr;
}

TalentPoolEntry const* ClasslessMgr::GetTalent(uint32 talentId) const
{
    auto itr = _talents.find(talentId);
    return itr != _talents.end() ? &itr->second : nullptr;
}

AbilityEntry const* ClasslessMgr::FindAbilityBySpell(uint32 spellId) const
{
    auto itr = _spellToFirst.find(spellId);
    return itr != _spellToFirst.end() ? GetAbility(itr->second) : nullptr;
}

uint32 ClasslessMgr::ForgedLine(std::string const& recipe) const
{
    auto itr = _forgedByRecipe.find(recipe);
    return itr != _forgedByRecipe.end() ? itr->second : 0;
}

uint32 ClasslessMgr::AbilityCost(AbilityEntry const& e) const
{
    return e.cost ? e.cost : cfg.abilityCostByRarity[uint8(e.rarity)];
}

uint32 ClasslessMgr::RollWeight(Rarity rarity, uint32 overrideWeight) const
{
    return overrideWeight ? overrideWeight : cfg.wcRarityWeights[uint8(rarity)];
}

// Rank IS rarity for talents, by the rank NUMBER: rank 1 common, rank 2
// uncommon, rank 3 rare, rank 4 epic, rank 5 legendary. (Mapping it to the
// talent's own rank span instead would call rank 2 of a two-rank talent
// "legendary", which is neither what the rules say nor rollable in practice.)
// A talent that is already rare in its own right never reads as less than that,
// and single-rank talents just keep their own tier.
Rarity ClasslessMgr::RankRarity(TalentPoolEntry const& t, uint8 rank) const
{
    if (t.maxRank <= 1 || !rank)
        return t.rarity;

    uint8 byRank = std::min<uint8>(uint8(rank - 1), 4);
    return Rarity(std::max<uint8>(byRank, uint8(t.rarity)));
}

// The longest wait on any rank of a line. Some spells carry it as their own
// cooldown and some as their category's -- Ice Block uses RecoveryTime, Divine
// Shield the category it shares with the other bubbles -- so both are read and
// the larger wins.
uint32 ClasslessMgr::LineCooldown(AbilityEntry const& e) const
{
    uint32 worst = 0;
    for (uint32 sp : e.ranks)
        if (SpellInfo const* info = sSpellMgr->GetSpellInfo(sp))
            worst = std::max({ worst, info->RecoveryTime, info->CategoryRecoveryTime });
    return worst;
}

// How much of a prize is this ability? Rarity drives the roll weight, the
// essence price and the colour, so it has to mean "how good is this", and the
// level an ability is learned at does not say that. Rating by level alone
// called Bloodlust legendary for being level 70, Backstab common and Pain
// Suppression common as well because its SpellLevel is 0.
//
// Three signals, strongest wins:
//
//   cooldown    the game's own statement of size. A twenty-minute Lay on Hands
//               and a no-cooldown Fireball are not the same kind of thing.
//   talent row  a spell taught from row R costs 5R points to reach, so the row
//               IS the tier: forty points in is a capstone by construction.
//   level       a floor only, capped at rare. It is when you MAY learn
//               something, not how strong it is, so it can lift a late
//               no-cooldown spell off the bottom but never make it epic.
Rarity ClasslessMgr::RarityFromPower(uint32 cooldownMs, uint32 talentRow, uint8 level) const
{
    uint8 tier = 0;
    for (uint8 i = 0; i < 4; ++i)
        if (cfg.rarityCooldownMs[i] && cooldownMs >= cfg.rarityCooldownMs[i])
            tier = std::max<uint8>(tier, uint8(i + 1));
    for (uint8 i = 0; i < 4; ++i)
        if (cfg.rarityTalentRow[i] && talentRow >= cfg.rarityTalentRow[i])
            tier = std::max<uint8>(tier, uint8(i + 1));
    for (uint8 i = 0; i < 2; ++i)
        if (cfg.rarityLevel[i] && level >= cfg.rarityLevel[i])
            tier = std::max<uint8>(tier, uint8(i + 1));
    return Rarity(std::min<uint8>(tier, uint8(Rarity::Legendary)));
}

// Pick which rank a roll lands on, weighted by that rank's rarity -- so rank 5
// shows up as rarely as any other legendary. Returns 0 when the talent is
// already maxed.
uint8 ClasslessMgr::RollTalentRank(TalentPoolEntry const& t, uint8 fromRank) const
{
    if (fromRank >= t.maxRank)
        return 0;

    // Weighted by RANK on its own ladder, not by the rank's rarity. A rank is
    // a whole talent point where a rarity is only which entry came up, so the
    // two are tuned separately.
    auto rankWeight = [&](uint8 r) -> uint32
    {
        return cfg.wcTalentRankWeights[std::min<uint8>(uint8(r - 1), 4)];
    };

    uint32 total = 0;
    for (uint8 r = fromRank + 1; r <= t.maxRank; ++r)
        total += rankWeight(r);

    if (!total)
        return fromRank + 1; // every weight configured to zero: lowest rank

    uint32 pick = urand(0, total - 1);
    for (uint8 r = fromRank + 1; r <= t.maxRank; ++r)
    {
        uint32 w = rankWeight(r);
        if (pick < w)
            return r;
        pick -= w;
    }
    return fromRank + 1;
}

// -------------------------------------------------------------------------
// Per-character state / persistence
// -------------------------------------------------------------------------

// The insert is what has to be guarded, not the CharState.
//
// Maps run on their own threads, so two of them reach this at the same moment
// whenever two players on different maps are seen for the first time. The
// insert can rehash, which relinks every bucket while the other thread is
// walking them, and the crash that came back from that was an ACCESS_VIOLATION
// inside _Try_emplace under Map::Update.
//
// The lock is released before LoadCharacter, which runs database queries and
// must not be holding a map-wide lock while it does. That is safe: a player is
// on one map and that map updates on one thread, so their entry is not shared,
// and an unordered_map insert does not invalidate references to other
// elements -- a CharState& a caller already holds stays good.
CharState& ClasslessMgr::GetState(Player* player)
{
    CharState* st = nullptr;
    {
        std::lock_guard<std::mutex> guard(_statesLock);
        st = &_states[player->GetGUID().GetCounter()];
    }
    if (!st->loaded)
        LoadCharacter(player, *st);
    return *st;
}

// Same lookup, creating nothing. For the per-tick callers: a character with no
// state loaded has nothing to push, and an insert does not belong on a path
// that runs for every player on every map update.
CharState* ClasslessMgr::FindState(Player* player)
{
    std::lock_guard<std::mutex> guard(_statesLock);
    auto itr = _states.find(player->GetGUID().GetCounter());
    return itr != _states.end() && itr->second.loaded ? &itr->second : nullptr;
}

void ClasslessMgr::UnloadState(ObjectGuid guid)
{
    std::lock_guard<std::mutex> guard(_statesLock);
    _states.erase(guid.GetCounter());
}

void ClasslessMgr::LoadCharacter(Player* player, CharState& st)
{
    uint32 guid = player->GetGUID().GetCounter();

    // bot/system account exemption (e.g. mod-playerbots random-bot accounts):
    // exempt characters play with vanilla class rules
    if (!cfg.exemptAccountPrefixes.empty())
    {
        if (QueryResult result = LoginDatabase.Query(
            "SELECT username FROM account WHERE id = {}", player->GetSession()->GetAccountId()))
        {
            std::string name = (*result)[0].Get<std::string>();
            std::transform(name.begin(), name.end(), name.begin(), ::tolower);
            for (std::string const& prefix : cfg.exemptAccountPrefixes)
            {
                std::string p = prefix;
                std::transform(p.begin(), p.end(), p.begin(), ::tolower);
                if (name.rfind(p, 0) == 0)
                {
                    st.exempt = true;
                    break;
                }
            }
        }
    }

    // Fixed for the session on purpose -- see CharState::runes.
    st.runes = cfg.includeDeathKnight && !st.exempt;

    if (QueryResult result = CharacterDatabase.Query(
        "SELECT mode, ability_essence, talent_essence, pity, rerolls, last_level, "
        "stat_str, stat_agi, stat_sta, stat_int, stat_spi, display_power, archetype, rebirths, "
        "run, lives, lives_max, run_data, shards, extra_life, no_auto_shot FROM cw_char_state WHERE guid = {}", guid))
    {
        Field* f = result->Fetch();
        st.mode = Mode(f[0].Get<uint8>());
        st.abilityEssence = f[1].Get<uint32>();
        st.talentEssence = f[2].Get<uint32>();
        st.pity = f[3].Get<uint32>();
        st.rerolls = f[4].Get<uint32>();
        st.lastProcessedLevel = f[5].Get<uint8>();
        for (uint8 i = 0; i < 5; ++i)
            st.statAlloc[i] = f[6 + i].Get<uint32>();
        st.displayPower = f[11].Get<uint8>();
        st.archetype = f[12].Get<uint32>();
        st.rebirths = f[13].Get<uint32>();
        st.run = f[14].Get<uint8>();
        TagRun(player, st.run);
        st.lives = f[15].Get<uint8>();
        st.livesMax = f[16].Get<uint8>();
        st.runData = f[17].Get<uint32>();
        if (st.run == uint8(ChallengeId::Pursued) && !st.runData)
            st.runData = HUNTER_LOGIN_GRACE_S;    // logged out with a hunter due or on them
        st.shards = f[18].Get<uint32>();
        st.extraLife = f[19].Get<uint8>();
        st.noAutoShot = f[20].Get<uint8>() != 0;
        CarryRunToUnlimitedLives(st);
    }

    if (QueryResult result = CharacterDatabase.Query(
        "SELECT spawn_id, creature_entry, levels, kills, stolen, kind, strength1, strength2, strength3, weakness, "
        "learned FROM cw_char_nemeses WHERE guid = {}", guid))
    {
        do
        {
            Field* f = result->Fetch();
            // A row from when a mark lay on a whole kind has no creature to
            // belong to. Its experience goes back to the Hero (NemesisTick).
            uint32 const spawnId = f[0].Get<uint32>();
            if (!spawnId)
            {
                st.nemesisOldXp = uint32(std::min<uint64>(uint64(st.nemesisOldXp) + f[4].Get<uint32>(), 0xFFFFFFFF));
                continue;
            }
            NemesisMark mark;
            mark.entry = f[1].Get<uint32>();
            mark.levels = f[2].Get<uint8>();
            mark.kills = f[3].Get<uint8>();
            mark.stolen = f[4].Get<uint32>();
            mark.kind = f[5].Get<uint8>();
            for (uint8 i = 0; i < NEMESIS_MAX_STRENGTHS; ++i)
                mark.strengths[i] = f[6 + i].Get<uint8>();
            mark.weakness = f[9].Get<uint8>();
            mark.learned = f[10].Get<uint8>();
            // A mark from before traits and the level offset: given what a
            // Marked nemesis has now. Saved with the next save.
            if (mark.strengths[0] == NS_NONE)
            {
                mark.levels = uint8(cfg.nemesisMarkedLevels);
                AddNemesisStrength(mark);
                mark.weakness = RollNemesisWeakness();
            }
            st.nemeses[spawnId] = mark;
        } while (result->NextRow());
    }

    if (QueryResult result = CharacterDatabase.Query(
        "SELECT creature_entry FROM cw_char_nemesis_heads WHERE guid = {}", guid))
    {
        do
            st.nemesisHeads.insert(result->Fetch()[0].Get<uint32>());
        while (result->NextRow());
    }

    if (QueryResult result = CharacterDatabase.Query(
        "SELECT vengeance, pending FROM cw_char_nemesis_run WHERE guid = {}", guid))
    {
        st.nemesisVengeance = result->Fetch()[0].Get<uint32>();
        std::string const pending = result->Fetch()[1].Get<std::string>();
        for (std::string_view entry : Acore::Tokenize(pending, ',', false))
            if (Optional<uint32> id = Acore::StringTo<uint32>(entry); id && IsNemesisTrophy(*id))
                st.nemesisPendingTrophies.push_back(*id);
    }
    else if (!st.nemesisHeads.empty() && st.run == uint8(ChallengeId::Nemesis))
    {
        // Heads from before Vengeance: each counts the level the Hero is now.
        st.nemesisVengeance = uint32(st.nemesisHeads.size()) * player->GetLevel();
        st.nemesisHeads.clear();
        SaveNemesisHeads(player->GetGUID(), st);
        SaveNemesisRun(player->GetGUID(), st);
    }
    if (QueryResult result = CharacterDatabase.Query(
        "SELECT effect, `rank` FROM cw_char_nemesis_charm WHERE guid = {}", guid))
    {
        do
        {
            Field* f = result->Fetch();
            uint8 const effect = f[0].Get<uint8>();
            if (effect > NS_NONE && effect < NS_COUNT)
                st.charmRanks[effect] = uint8(std::min<uint32>(f[1].Get<uint8>(), NEMESIS_CHARM_MAX_RANK));
        } while (result->NextRow());
    }

    // The character's own build, when it follows one. Anything the realm has
    // since turned off is dropped rather than followed.
    if (QueryResult result = CharacterDatabase.Query(
        "SELECT name, abilities, talents FROM cw_char_custom_archetype WHERE guid = {}", guid))
    {
        Field* f = result->Fetch();
        Archetype& arch = st.custom;
        arch.id = CUSTOM_ARCHETYPE;
        arch.name = f[0].Get<std::string>();
        // kept alive here: Tokenize hands back views into the string it is given
        std::string const abilitiesCsv = f[1].Get<std::string>();
        std::string const talentsCsv = f[2].Get<std::string>();
        for (auto const& tok : Acore::Tokenize(abilitiesCsv, ',', false))
        {
            uint32 id = 0;
            uint8 wait = 0;
            if (ParseAbilityEntry(tok, id, wait))
                if (AbilityEntry const* e = GetAbility(id); e && e->enabled)
                    arch.AddAbility(id, wait);
        }
        for (auto const& tok : Acore::Tokenize(talentsCsv, ',', false))
        {
            uint32 id = 0, rank = 0;
            uint8 wait = 0;
            if (ParseTalentEntry(tok, id, rank, wait) && rank)
                if (TalentPoolEntry const* t = GetTalent(id); t && t->enabled)
                    arch.AddTalent(id, uint8(std::min<uint32>(rank, t->maxRank)), wait);
        }
    }
    if (st.archetype == CUSTOM_ARCHETYPE && st.custom.id != CUSTOM_ARCHETYPE)
        st.archetype = 0;   // its row is gone: follow nothing rather than a build that is not there

    // The best each challenge has gone, for the picker.
    if (QueryResult result = CharacterDatabase.Query(
        "SELECT challenge, MAX(level_reached), MAX(finished) FROM cw_char_runs WHERE guid = {} GROUP BY challenge", guid))
    {
        do
        {
            Field* f = result->Fetch();
            st.runBest[f[0].Get<uint8>()] = { f[1].Get<uint8>(), f[2].Get<uint8>() != 0 };
        } while (result->NextRow());
    }

    if (QueryResult result = CharacterDatabase.Query(
        "SELECT first_spell, source, locked FROM cw_char_abilities WHERE guid = {}", guid))
    {
        do
        {
            Field* f = result->Fetch();
            OwnedAbility owned;
            owned.source = GrantSource(f[1].Get<uint8>());
            owned.locked = f[2].Get<bool>();
            st.abilities[f[0].Get<uint32>()] = owned;
        } while (result->NextRow());
    }

    if (QueryResult result = CharacterDatabase.Query(
        "SELECT talent_id, talent_rank FROM cw_char_talents WHERE guid = {}", guid))
    {
        do
        {
            Field* f = result->Fetch();
            st.talents[f[0].Get<uint32>()] = f[1].Get<uint8>();
        } while (result->NextRow());
    }

    if (QueryResult result = CharacterDatabase.Query(
        "SELECT is_talent, entry, rolls_left FROM cw_char_bans WHERE guid = {}", guid))
    {
        do
        {
            Field* f = result->Fetch();
            RollBan ban;
            ban.isTalent = f[0].Get<bool>();
            ban.entry = f[1].Get<uint32>();
            ban.rollsLeft = f[2].Get<int32>();
            st.bans.push_back(ban);
        } while (result->NextRow());
    }

    st.loaded = true;
}

void ClasslessMgr::SaveState(Player* player)
{
    CharState& st = GetState(player);
    CharacterDatabase.Execute(
        "REPLACE INTO cw_char_state (guid, mode, ability_essence, talent_essence, pity, rerolls, last_level, "
        "stat_str, stat_agi, stat_sta, stat_int, stat_spi, display_power, archetype, rebirths, "
        "run, lives, lives_max, run_data, shards, extra_life, no_auto_shot) "
        "VALUES ({}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {})",
        player->GetGUID().GetCounter(), uint32(st.mode), st.abilityEssence, st.talentEssence, st.pity,
        st.rerolls, st.lastProcessedLevel,
        st.statAlloc[0], st.statAlloc[1], st.statAlloc[2], st.statAlloc[3], st.statAlloc[4],
        uint32(st.displayPower), st.archetype, st.rebirths,
        uint32(st.run), uint32(st.lives), uint32(st.livesMax), st.runData, st.shards, uint32(st.extraLife),
        st.noAutoShot ? 1 : 0);
}

void ClasslessMgr::SaveNemeses(ObjectGuid guid, CharState const& st)
{
    uint32 const low = guid.GetCounter();
    CharacterDatabase.Execute("DELETE FROM cw_char_nemeses WHERE guid = {}", low);
    for (auto const& [spawnId, mark] : st.nemeses)
        CharacterDatabase.Execute(
            "INSERT INTO cw_char_nemeses (guid, spawn_id, creature_entry, levels, kills, stolen, kind, strength1, "
            "strength2, strength3, weakness, learned) VALUES ({}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {})",
            low, spawnId, mark.entry, uint32(mark.levels), uint32(mark.kills), mark.stolen, uint32(mark.kind),
            uint32(mark.strengths[0]), uint32(mark.strengths[1]), uint32(mark.strengths[2]), uint32(mark.weakness),
            uint32(mark.learned));
}

void ClasslessMgr::SaveNemesisHeads(ObjectGuid guid, CharState const& st)
{
    uint32 const low = guid.GetCounter();
    CharacterDatabase.Execute("DELETE FROM cw_char_nemesis_heads WHERE guid = {}", low);
    for (uint32 entry : st.nemesisHeads)
        CharacterDatabase.Execute("INSERT INTO cw_char_nemesis_heads (guid, creature_entry) VALUES ({}, {})",
            low, entry);
}

bool ClasslessMgr::SetDisplayPower(Player* player, uint8 powerIdx, std::string* err)
{
    if (IsExempt(player))
    {
        if (err) *err = "This character is not a Hero.";
        return false;
    }
    if (powerIdx != POWER_MANA && powerIdx != POWER_RAGE && powerIdx != POWER_ENERGY && powerIdx != 255)
    {
        if (err) *err = "Pick mana, rage or energy.";
        return false;
    }

    CharState& st = GetState(player);
    st.displayPower = powerIdx;
    CharacterDatabase.Execute("UPDATE cw_char_state SET display_power = {} WHERE guid = {}",
        uint32(powerIdx), player->GetGUID().GetCounter());
    ApplyDisplayPower(player);
    return true;
}

// Only the bar's power type changes. Unit::setPowerType also resets the pool
// it switches to (rage to 0, energy's maximum back to 100), and this runs after
// every form change, because Player::InitDataForForm puts the bar back on the
// class's mana: a Hero on the rage bar lost all their rage to Stealth, Ghost
// Wolf or leaving Bear Form, and a Vigor build lost its extra energy. Every
// Hero already has a real maximum in each pool (UniversalResources).
void ClasslessMgr::ApplyDisplayPower(Player* player)
{
    CharState& st = GetState(player);
    if (st.exempt || st.displayPower == 255)
        return;
    if (player->getPowerType() == Powers(st.displayPower))
        return;
    player->SetByteValue(UNIT_FIELD_BYTES_0, 3, st.displayPower);
    if (player->GetGroup())
        player->SetGroupUpdateFlag(GROUP_UPDATE_FLAG_POWER_TYPE);
}

void ClasslessMgr::SaveBans(ObjectGuid guid, CharState const& st)
{
    uint32 low = guid.GetCounter();
    CharacterDatabase.Execute("DELETE FROM cw_char_bans WHERE guid = {}", low);
    for (RollBan const& ban : st.bans)
        CharacterDatabase.Execute(
            "INSERT INTO cw_char_bans (guid, is_talent, entry, rolls_left) VALUES ({}, {}, {}, {})",
            low, ban.isTalent ? 1 : 0, ban.entry, ban.rollsLeft);
}

// -------------------------------------------------------------------------
// Lifecycle
// -------------------------------------------------------------------------

// Riding comes with being a Hero.
//
// It is not class power and it is not in the classless library, so it never
// rolls and cannot be bought with essence -- but a Hero who ROLLS a class mount
// still needs the skill to sit on it, and paying a trainer for something the
// module hands out to everyone else is just a tax. So it is given, on the
// schedule the trainers use.
//
// That schedule matters. The riding spells carry no level of their own (every
// one of them reads SpellLevel 0 in Spell.dbc); the gate lives entirely in
// npc_trainer and in each mount item's own RequiredLevel. Handing all four out
// at level 1 would therefore lean completely on mount items being level-gated,
// which is a realm-by-realm question. Following the trainer levels cannot
// outrun anything, because it IS what the trainers do. A realm that wants them
// all at once only has to set every level in Riding.Grants to 1.
uint32 ClasslessMgr::GrantRidingSkill(Player* player)
{
    if (!cfg.ridingEnable || cfg.ridingGrants.empty())
        return 0;
    if (GetState(player).exempt)
        return 0;   // bots ride by the normal rules

    GrantGuard guard(_applyingGrant);
    uint32 const level = player->GetLevel();
    uint32 taught = 0;
    for (auto const& [spellId, atLevel] : cfg.ridingGrants)
    {
        if (level < atLevel || player->HasSpell(spellId))
            continue;
        if (!sSpellMgr->GetSpellInfo(spellId))
        {
            LOG_WARN("module.classless", "Riding.Grants lists spell {}, which does not exist", spellId);
            continue;
        }
        player->learnSpell(spellId);
        ++taught;
        Msg(player, Acore::StringFormat("You have learned {}. Riding is trained for every Hero.",
            SpellName(spellId)));
    }
    return taught;
}

// Runeforging comes with being a Hero, on the schedule its trainer uses.
//
// It is not class power and it is not in the classless library, so it never
// rolls and cannot be bought with essence. Each rune is a RECIPE: the forge
// window lists it, not the spellbook, and it is castable only through
// Runeforging (53428), which is a trade skill the pool does not stock. A
// rolled rune would be a card that does nothing.
//
// Nothing else can reach it. Runeforging is on no trainer list a Hero can use:
// the only vendor is the Death Knight class trainer, which checks the
// customer's class. The spell itself is a trade skill, so the pool filters it
// out with the professions and it can be neither rolled nor bought.
//
// The skill LINE is already open to every chassis -- cw_world_skillraceclass.sql
// adds an unrestricted SkillRaceClassInfo row for 776, without which
// Player::LearnDefaultSkill would refuse it, since the DBC lists the line for
// class mask 0x20 alone. The SetSkill below is what makes the grant hold
// anyway on a realm that has not applied that file, and what puts the line
// back if anything took it away.
//
// Nothing rides along with that SetSkill. Every SkillLineAbility row on line
// 776 carries ClassMask 0x20 and learnSkillRewardedSpells checks it, so this
// list is the only source.
uint32 ClasslessMgr::GrantRuneforging(Player* player)
{
    if (!cfg.runeforgingEnable || cfg.runeforgingGrants.empty())
        return 0;
    if (GetState(player).exempt)
        return 0;   // bots forge by the normal rules

    // DeathKnightLevel: with DeathKnight.EarlyLevels on, the runes come on the
    // same spread as the Death Knight's other abilities
    uint32 const level = player->GetLevel();
    bool due = false;
    for (auto const& grant : cfg.runeforgingGrants)
        if (level >= DeathKnightLevel(grant.second))
        {
            due = true;
            break;
        }
    if (!due)
        return 0;

    GrantGuard guard(_applyingGrant);

    // Re-checked on every login, not only when a spell is new: whatever takes
    // the line away takes the recipes with it.
    if (!player->HasSkill(uint16(RUNEFORGING_SKILL_LINE)))
        player->SetSkill(uint16(RUNEFORGING_SKILL_LINE), 0, 1, 1);

    uint32 taught = 0;
    for (auto const& [spellId, atLevel] : cfg.runeforgingGrants)
    {
        if (level < DeathKnightLevel(atLevel) || player->HasSpell(spellId))
            continue;
        if (!sSpellMgr->GetSpellInfo(spellId))
        {
            LOG_WARN("module.classless", "Runeforging.Grants lists spell {}, which does not exist", spellId);
            continue;
        }
        player->learnSpell(spellId);
        ++taught;
        Msg(player, Acore::StringFormat("You have learned {}. Runeforging is trained for every Hero.",
            SpellName(spellId)));
    }
    return taught;
}

void ClasslessMgr::TeachProficiencies(Player* player)
{
    if (!cfg.teachProficiencies)
        return;

    GrantGuard guard(_applyingGrant);

    for (uint32 spellId : TaughtSpells(FindState(player), player))
        if (sSpellMgr->GetSpellInfo(spellId) && !player->HasSpell(spellId))
            player->learnSpell(spellId);

    // Teaching is all this does. It hands over the proficiency SPELL, which is
    // what lets a Hero wear or wield the thing at all, and stops there.
    //
    // It used to end with UpdateSkillsToMaxSkillsForLevel(), which writes every
    // level-ranged skill straight to the cap -- so a Hero had all fifteen
    // weapon skills topped up again on every login. Nothing here asks for that
    // and nothing here does it now.
    //
    // learnSpell is the whole grant, so the skill lands through the core's own
    // addSpell path and comes out at exactly the rank a trainer leaves it at:
    // SpellMgr::LoadSpellLearnSkills gives every SPELL_EFFECT_SKILL a value of
    // 1 (Riding is the only exception) with the max the spell's own step says.
    // It then rises by use, the same as for anyone else on the realm. Ranking
    // up is for ability lines.
}

// Every spell the module hands out for free, proficiencies and the abilities
// that make them usable.
//
// One list, because two places need the same answer: TeachProficiencies grants
// them, and SyncSpellbookTabs has to keep their skill lines. Player::SetSkill
// unlearns every spell on a line it removes, so a line whose only occupant is a
// taught spell must still be wanted -- Auto Shot lives on Marksmanship, a class
// line, and the sweep took it straight back inside the same login, every login,
// before anything reached character_spell.
void ClasslessMgr::PushCorrectionsUnlessBulk(Player* player)
{
    if (!_bulkCorrections)
        PushSpellCorrections(player);
}

std::vector<uint32> ClasslessMgr::TaughtSpells(CharState const* st, Player const* player) const
{
    std::vector<uint32> out;
    if (!cfg.teachProficiencies)
        return out;

    out.assign(cfg.proficiencySpells.begin(), cfg.proficiencySpells.end());

    // A ranged proficiency without its use-ability is a dead skill: 5019 only
    // shoots WANDS -- bows/guns/crossbows fire with 3018 (Shoot) and thrown
    // weapons with 2764 (Throw). Teach those alongside their proficiencies
    // even when an older conf list predates them.
    auto listed = [&](uint32 id)
    {
        return std::find(cfg.proficiencySpells.begin(), cfg.proficiencySpells.end(), id) != cfg.proficiencySpells.end();
    };
    // Auto Shot goes with them, the same as Parry below: it is what makes a bow
    // a weapon, not a power to roll or buy. BuildLibrary keeps everything in
    // this list out of the pool, so it never turns up as a card either.
    if (listed(264) || listed(266) || listed(5011))
    {
        out.push_back(3018);   // Shoot (bow / gun / crossbow)
        // Only while a bow, gun or crossbow is actually equipped. Auto Shot
        // carries SPELL_ATTR4_AUTO_RANGED_COMBAT, and the 3.3.5 client, for
        // any character that KNOWS such a spell (cvar autoRangedCombat,
        // default on), turns every Attack into hunter mode: beyond melee
        // reach it holds melee off and casts Auto Shot instead. A melee Hero
        // with an empty ranged slot, or a bow kept for its stats and no
        // ammo, got "Out of ammo" on every pull and no swing until the mob
        // closed in (issue 18). The client only enters that mode while the
        // spell is known, so the spell comes and goes with the weapon.
        // Settings can also turn it off for good. Shoot still fires a bow.
        if ((!st || !st->noAutoShot) && (!player || HasAutoShotWeapon(player)))
            out.push_back(75);     // Auto Shot
    }
    if (listed(2567))
        out.push_back(2764);   // Throw

    // Parry. Without the spell a Hero never parries, whatever weapon or stats
    // they carry, and nothing else can hand it over: it lives on Defense, not
    // a class line, so the library never stocks it, and the only teachers are
    // class trainers. Every tank build was going without it, and Riposte and
    // Counterattack, which fire off a parry, could never fire at all.
    //
    // Unconditional rather than a ProficiencySpells entry. A realm's live conf
    // already holds the list and would never pick up a new default.
    out.push_back(3127);

    return out;
}

bool ClasslessMgr::SetAutoShotOff(Player* player, bool off, std::string* err)
{
    CharState& st = GetState(player);
    if (st.exempt)
    {
        if (err) *err = "This character does not walk the Hero's path.";
        return false;
    }
    st.noAutoShot = off;
    SaveState(player);
    SyncAutoShot(player);
    Msg(player, off ? "Auto Shot is off. You will not be taught it again until you turn it back on in Settings."
                    : "Auto Shot is back. It is taught while a bow, gun or crossbow is equipped.");
    return true;
}

bool ClasslessMgr::HasAutoShotWeapon(Player const* player)
{
    // Auto Shot's own EquippedItemSubClassMask: bow, gun, crossbow. Thrown
    // weapons use Throw and wands use their Shoot, neither of which puts the
    // client in hunter mode.
    Item const* ranged = player ? player->GetWeaponForAttack(RANGED_ATTACK) : nullptr;
    if (!ranged)
        return false;
    switch (ranged->GetTemplate()->SubClass)
    {
        case ITEM_SUBCLASS_WEAPON_BOW:
        case ITEM_SUBCLASS_WEAPON_GUN:
        case ITEM_SUBCLASS_WEAPON_CROSSBOW:
            return true;
        default:
            return false;
    }
}

void ClasslessMgr::SyncAutoShot(Player* player)
{
    if (!cfg.enabled || !cfg.teachProficiencies || !player)
        return;
    CharState* st = FindState(player);
    if (!st || st->exempt)
        return;

    constexpr uint32 AUTO_SHOT = 75;
    std::vector<uint32> const taught = TaughtSpells(st, player);
    bool const want = std::find(taught.begin(), taught.end(), AUTO_SHOT) != taught.end();
    if (want == player->HasSpell(AUTO_SHOT))
        return;

    {
        GrantGuard guard(_applyingGrant);
        if (want)
        {
            if (sSpellMgr->GetSpellInfo(AUTO_SHOT))
                player->learnSpell(AUTO_SHOT);
        }
        else
        {
            // Unit::_UpdateAutoRepeatSpell never cancels a failing Auto Shot
            // (id 75 is special-cased), so one that ran out of ammo sits in
            // the autorepeat slot until something interrupts it. Interrupting
            // it here also sends the client its cancel, which is what drops
            // the client's own "auto shot running" mark.
            if (Spell const* current = player->GetCurrentSpell(CURRENT_AUTOREPEAT_SPELL))
                if (current->GetSpellInfo() && current->GetSpellInfo()->Id == AUTO_SHOT)
                    player->InterruptSpell(CURRENT_AUTOREPEAT_SPELL);
            // The packet goes with it: the client clears its hunter-mode spell
            // only when its own spellbook loses the spell.
            player->removeSpell(AUTO_SHOT, SPEC_MASK_ALL, false);
            // If an Attack had already put the client in hunter mode, losing
            // the spell leaves that mode engaged but idle: its per-frame
            // routine bails before it reaches the melee start or the stop on
            // target death, and a right-click sees the mode flag and does
            // nothing. SMSG_CANCEL_COMBAT is the message whose client handler
            // runs the full stop (0x14E -> CGUnit_C stop attack), which clears
            // the flag, unregisters the routine and drops the pending shot.
            // A swing in progress ends with it; the next right-click starts it
            // again, which is what a plain melee character gets anyway.
            player->SendAttackSwingCancelAttack();
        }
    }
    // a Marksmanship tab that held nothing else comes and goes with it
    SyncSpellbookTabs(player, true);
}

// Force every Hero onto the single configured chassis class.
//
// This is what makes the system genuinely classless. While characters keep
// whatever class the creation screen sent, the core's own per-class math
// differs between them — base stats, base health and mana, which stat feeds
// attack power, the crit and dodge conversion ratios — and picking a class
// quietly becomes a build decision again. One chassis for everyone makes that
// math identical by construction instead of by correction, so the class chosen
// at creation is nothing but the model and the name (which reads "Hero"
// anyway once the client patch is installed).
//
// Called at creation and at every login, so characters made before the module
// was installed convert on their next login.
bool ClasslessMgr::EnforceChassis(Player* player)
{
    if (!cfg.enabled || !player)
        return false;
    if (IsExempt(player))          // bots/system accounts keep vanilla classes
        return false;

    uint8 const want = cfg.chassisClass;
    if (!want || player->getClass() == want)
        return false;

    // The chassis is compiled in, not configured, so this cannot be a bad id
    // from a conf file; it can only fail if ChrClasses.dbc is missing.
    ChrClassesEntry const* entry = sChrClassesStore.LookupEntry(want);
    if (!entry)
    {
        LOG_ERROR("module.classless",
                  "mod-classless-wildcard: class id {} is not in ChrClasses.dbc — "
                  "leaving characters on their original class", want);
        return false;
    }

    uint8 const from = player->getClass();

    // the core's own way of changing a unit's class
    player->SetByteValue(UNIT_FIELD_BYTES_0, 1, want);
    player->setPowerType(Powers(entry->powerType));

    // rebuild everything that is derived from the class
    player->InitStatsForLevel(true);
    player->InitTaxiNodesForLevel();
    player->InitTalentForLevel();
    player->UpdateAllStats();
    player->SetFullHealth();
    if (player->getPowerType() == POWER_MANA)
        player->SetPower(POWER_MANA, player->GetMaxPower(POWER_MANA));

    // armor/weapon skills came from the old class; the chassis re-teaches the
    // full classless set anyway
    TeachProficiencies(player);

    // persist immediately: characters.class is written from this field, and a
    // crash before the next periodic save would leave the client and the DB
    // disagreeing about what the character is
    player->SaveToDB(false, false);

    LOG_INFO("module.classless",
             "mod-classless-wildcard: {} converted from class {} to chassis class {} ({})",
             player->GetName(), from, want, entry->name[0] ? entry->name[0] : "?");
    return true;
}

bool ClasslessMgr::ApplyStarterGear(Player* player)
{
    // Runs at character creation (so the character-select preview shows the
    // neutral outfit instead of the shell class's plate) and again in the
    // first-login kit. Exempt characters (bots/system) keep vanilla gear.
    if (!cfg.enabled || !cfg.starterKitEnable || IsExempt(player))
        return false;

    bool changed = false;
    if (cfg.starterKitStripEquipped)
        for (uint8 slot = EQUIPMENT_SLOT_START; slot < EQUIPMENT_SLOT_END; ++slot)
            if (player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            {
                player->DestroyItem(INVENTORY_SLOT_BAG_0, slot, true);
                changed = true;
            }

    // empty equip slots mean StoreNewItemInBestSlots equips the outfit (shirt/
    // pants/boots) rather than dropping it into the bags
    for (auto const& [itemId, count] : cfg.starterKitEquip)
        changed = player->StoreNewItemInBestSlots(itemId, count) || changed;
    return changed;
}

void ClasslessMgr::HandleFirstLogin(Player* player)
{
    if (!cfg.enabled)
        return;

    CharState& st = GetState(player);
    if (st.exempt)
        return;
    st.mode = cfg.allowModeChoice ? Mode::Unchosen : Mode(cfg.defaultMode);
    st.abilityEssence = cfg.startingAbilityEssence;
    st.talentEssence = 0;
    st.lastProcessedLevel = player->GetLevel();

    // clean slate: a Hero starts with NO class abilities — everything comes
    // through essences (classless) or rolls (wildcard)
    StripUnearnedSpells(player);

    // With the chassis spells gone there is nothing left under the chassis
    // class's own tab, so take the tab away too. This is the one moment it
    // costs nothing, and the only time the module removes a skill line.
    SyncSpellbookTabs(player, true);

    // neutral Hero starter kit
    if (cfg.starterKitEnable)
    {
        // Strip the shell class's default BACKPACK items (the equipped gear is
        // handled by ApplyStarterGear, already run at character creation). Both
        // are stripped so the Hero begins from a clean slate rather than
        // duplicating the neutral kit on top of the shell class's starters.
        if (cfg.starterKitStripEquipped)
            for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
                if (player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
                    player->DestroyItem(INVENTORY_SLOT_BAG_0, slot, true);

        // (re)apply the visible outfit -- idempotent with the character-create pass
        ApplyStarterGear(player);

        // an extra bag, equipped in a bag slot, so the Hero has room for the kit
        // (StoreNewItemInBestSlots equips a bag into a free bag slot)
        if (cfg.starterKitBag)
            player->StoreNewItemInBestSlots(cfg.starterKitBag, 1);
        // weapons and consumables go into the bags, unequipped -- the Hero picks
        // up the neutral weapons from there when they want them
        for (auto const& [itemId, count] : cfg.starterKitItems)
        {
            uint32 give = count;
            // Safety net: a non-stackable item with a big count (a stale conf
            // with "throwing axe x200", say) would fill every bag slot with
            // copies. Cap non-stackables at 2 (dual-wield pairs are legit).
            if (ItemTemplate const* proto = sObjectMgr->GetItemTemplate(itemId))
                if (proto->GetMaxStackSize() <= 1 && give > 2)
                {
                    LOG_WARN("module.classless", "StarterKit.Items: item {} does not stack; count {} clamped to 1", itemId, count);
                    give = 1;
                }
            player->AddItem(itemId, give);
        }

        // The backpack strip above also destroys the creation Hearthstone (and
        // non-native shell-class race combos never get one from the DBC outfit
        // at all). Every Hero must keep one -- put it back.
        constexpr uint32 HEARTHSTONE = 6948;
        if (!player->HasItemCount(HEARTHSTONE, 1))
            player->AddItem(HEARTHSTONE, 1);
    }

    TeachProficiencies(player);

    if (st.mode == Mode::Wildcard)
    {
        GrantGuard noReveal(_revealSuppress); // starting hand shows these
        for (uint32 i = 0; i < cfg.wcStartingAbilities; ++i)
            RollAbility(player);
    }

    SaveState(player);

    if (cfg.announce)
    {
        if (st.mode == Mode::Unchosen)
        {
            Msg(player, "Welcome, Hero! Your race keeps its racial traits. You carry mana, rage and energy at "
                        "once, every stat is worth having, and every spell, talent, weapon and armor type in the "
                        "game is open to you.");
            Msg(player, Acore::StringFormat("Choose your path before level {} in |cffffff00/cw|r or at the "
                        "|cffffff00Hero Advancement|r NPC: Classless, where you buy every ability, or Wildcard, "
                        "where the dice deal them. Choose nothing and you walk the {} path. This character "
                        "keeps its path for good.", uint32(cfg.modeChoiceDeadline),
                        cfg.defaultMode == uint8(Mode::Wildcard) ? "Wildcard" : "Classless"));
        }
        else
            AnnounceState(player);
    }
}

// Essence for the levels a Hero gained before choosing the Classless path.
// The level-up loop pays only a Classless Hero, so those levels went unpaid.
static void PayMissedEssence(ClasslessWildcard::CharState& st, ClasslessWildcard::Config const& cfg, uint8 level)
{
    uint8 const upTo = std::min(level, st.lastProcessedLevel);
    for (uint8 lvl = 2; lvl <= upTo; ++lvl)
    {
        if (lvl >= cfg.essenceStartLevel)
            st.abilityEssence += cfg.abilityEssencePerLevel;
        if (lvl >= cfg.talentEssenceStartLevel)
            st.talentEssence += cfg.talentEssencePerLevel;
    }
}

// The choice window has closed with nothing chosen, so the realm default takes
// over. This has to happen on LEVEL-UP as well as at login: SetMode refuses
// once the Hero is at the deadline level, so a player who reached it during a
// session was left with no mode at all -- no essence income, no rolls, and the
// NPC answering "your path is locked in" to both buttons -- until they relogged.
bool ClasslessMgr::ApplyDefaultMode(Player* player)
{
    CharState& st = GetState(player);
    if (st.exempt || st.mode != Mode::Unchosen || player->GetLevel() < cfg.modeChoiceDeadline)
        return false;

    st.mode = Mode(cfg.defaultMode);
    if (st.mode == Mode::Classless)
        PayMissedEssence(st, cfg, player->GetLevel());
    if (st.mode == Mode::Wildcard)
    {
        GrantGuard noReveal(_revealSuppress); // the starting hand shows these
        for (uint32 i = 0; i < cfg.wcStartingAbilities; ++i)
            RollAbility(player);
    }
    if (cfg.announce)
        Msg(player, st.mode == Mode::Wildcard
            ? "You did not choose a path in time, so the Wildcard chose for you. Your starting abilities have been dealt."
            : "You did not choose a path in time, so you walk the Classless path. Spend your Ability Essence at the Hero Advancement NPC.");
    return true;
}

void ClasslessMgr::HandleLogin(Player* player)
{
    if (!cfg.enabled)
        return;

    CharState& st = GetState(player);
    if (st.exempt)
        return;

    // characters created before the module was installed
    if (st.lastProcessedLevel == 0)
    {
        st.abilityEssence = cfg.startingAbilityEssence;
        st.lastProcessedLevel = 1;
    }

    ApplyDefaultMode(player);

    TeachProficiencies(player);
    GrantRidingSkill(player);
    GrantRuneforging(player);
    ApplyStatMods(player);
    ApplyRebirthMods(player);
    GrantRebirthTitles(player);
    // characters who passed the line before this rule existed, or while
    // logged out
    ClearStaleLocks(player);

    // A line the Hero owns that is now taught free (Auto Shot, rolled or
    // bought while it was still in the pool). The spell stays, TeachProficiencies
    // has just taught it; the slot it took goes back. A rolled card is dealt
    // again, a bought one is refunded at what it cost.
    {
        std::vector<uint32> const taught = TaughtSpells();
        std::vector<std::pair<uint32, GrantSource>> freed;
        for (auto const& [first, owned] : st.abilities)
            if (!GetAbility(first) && std::find(taught.begin(), taught.end(), first) != taught.end())
                freed.emplace_back(first, owned.source);
        for (auto const& [first, source] : freed)
        {
            st.abilities.erase(first);
            CharacterDatabase.Execute("DELETE FROM cw_char_abilities WHERE guid = {} AND first_spell = {}",
                                      player->GetGUID().GetCounter(), first);
            std::string line = Acore::StringFormat("{} is now taught to every Hero.", SpellName(first));
            if (source == GrantSource::Rolled && st.mode == Mode::Wildcard)
            {
                if (uint32 dealt = RollAbility(player, GrantSource::Rolled))
                    line += Acore::StringFormat(" {} takes its place.", SpellName(dealt));
            }
            else if (source == GrantSource::Picked)
                if (SpellInfo const* info = sSpellMgr->GetSpellInfo(first))
                {
                    uint32 const cost = cfg.abilityCostByRarity[uint8(RarityFromPower(
                        std::max(info->RecoveryTime, info->CategoryRecoveryTime), 0, uint8(info->SpellLevel)))];
                    st.abilityEssence += cost;
                    line += Acore::StringFormat(" {} Ability Essence is back.", cost);
                }
            Msg(player, line);
        }
        if (!freed.empty())
            SaveState(player);
    }

    // A talent that has since left the list turns
    // into the ability it stood for: the line is granted at no cost, the
    // Talent Essence comes back on the Classless path, and the talent row goes.
    {
        std::vector<uint32> gone;
        for (auto const& [talentId, rank] : st.talents)
            if (_replacedTalents.count(talentId))
                gone.push_back(talentId);
        for (uint32 talentId : gone)
        {
            TalentPoolEntry const& t = _replacedTalents.at(talentId);
            GrantSource source = st.mode == Mode::Wildcard ? GrantSource::Rolled : GrantSource::Picked;
            for (uint32 first : t.abilityLines)
                if (!st.abilities.count(first))
                    if (AbilityEntry const* e = GetAbility(first))
                        GrantAbilityInternal(player, *e, source, true, false);
            // the talent's own spell, unless it is a rank of a line now owned
            for (uint8 r = 0; r < t.maxRank; ++r)
                if (t.rankSpells[r] && player->HasSpell(t.rankSpells[r]) && !FindAbilityBySpell(t.rankSpells[r]))
                    player->removeSpell(t.rankSpells[r], SPEC_MASK_ALL, false);
            if (st.mode == Mode::Classless)
                st.talentEssence += cfg.talentCostPerRank;
            st.talents.erase(talentId);
            CharacterDatabase.Execute("DELETE FROM cw_char_talents WHERE guid = {} AND talent_id = {}",
                                      player->GetGUID().GetCounter(), talentId);
            if (!t.abilityLines.empty())
                Msg(player, Acore::StringFormat("{} is an ability now. It is in your build{}.",
                    SpellName(t.abilityLines[0]),
                    st.mode == Mode::Classless ? ", and its Talent Essence is back" : ""));
        }
    }

    // A talent that lost ranks since the character bought it. The tree is
    // authored data and a redesign can shorten one; when that happens the rank
    // spell they hold was deleted with it, so the talent reads as owned and
    // does nothing at all. Clamp to what the talent offers now, which re-grants
    // the top rank it does have, and give back what the missing ranks cost on
    // the path where they cost something.
    {
        std::vector<std::pair<uint32, uint8>> shrunk;
        for (auto const& [talentId, rank] : st.talents)
            if (TalentPoolEntry const* t = GetTalent(talentId); t && t->maxRank && rank > t->maxRank)
                shrunk.emplace_back(talentId, rank);
        for (auto const& [talentId, rank] : shrunk)
        {
            TalentPoolEntry const* t = GetTalent(talentId);
            if (!t)
                continue;
            GrantTalentRankInternal(player, *t, t->maxRank, true);

            uint32 refunded = 0;
            if (st.mode == Mode::Classless && cfg.refundOnUnlearn && !cfg.talentFlatCost)
            {
                refunded = cfg.talentCostPerRank * uint32(rank - t->maxRank);
                st.talentEssence += refunded;
            }
            std::string line = Acore::StringFormat(
                "{} now has {} rank{}, so yours is set to {}.",
                SpellName(t->rankSpells[0]), t->maxRank, t->maxRank == 1 ? "" : "s", t->maxRank);
            if (refunded)
                line += Acore::StringFormat(" {} Talent Essence is back.", refunded);
            Msg(player, line);
        }
    }

    // A talent still on the list that carries an ability line hands it over
    // now, so the spell starts ranking up like everyone else's. Ability
    // talents themselves left the list at load and are migrated above; this
    // catches anything that kept its line.
    {
        std::vector<std::pair<TalentPoolEntry const*, uint32>> due;
        for (auto const& [talentId, rank] : st.talents)
            if (TalentPoolEntry const* t = GetTalent(talentId))
                for (uint32 first : t->abilityLines)
                    if (!st.abilities.count(first))
                        due.emplace_back(t, first);
        for (auto const& [t, first] : due)
            if (AbilityEntry const* e = GetAbility(first))
                if (!st.abilities.count(first))
                    GrantAbilityInternal(player, *e, GrantSource::Talent, true, false);
    }

    // Sweep again on every login, not just the first. The chassis class's own
    // spells come back on their own -- a Hero was showing Holy Light in the
    // Paladin tab of a spellbook they never trained -- and a first-login-only
    // strip leaves anything that arrives later in place permanently.
    // Tabs first, then the sweep. LoadFromDB has already re-added the chassis
    // class's skill lines on the way in, so this is where they come back off --
    // and adding a line hands out its learned-on-skill spells, which the sweep
    // then takes back.
    SyncSpellbookTabs(player, true);

    if (uint32 removed = StripUnearnedSpells(player))
            LOG_DEBUG("module.classless",
                      "mod-classless-wildcard: removed {} unearned spell(s) from {} at login",
                      removed, player->GetName());

    // Hand over any stance or form the build needs and does not have, then
    // take back the free extras nothing needs any more.
    SyncRequiredForms(player);
    PruneCompanions(player);
    DismissOrphanedSummons(player);

    // catch up levels gained while the module was off / before install
    if (st.lastProcessedLevel < player->GetLevel())
        HandleLevelUp(player, st.lastProcessedLevel);
    else
        UpdateAbilityRanks(player);

    // Last, once every spell this login was going to teach has been taught.
    RestoreDroppedActionButtons(player);

    // After everything this login applied, and behind whatever the core sent
    // while the character was loading.
    player->m_Events.AddEventAtOffset([player]() { sClasslessMgr->SyncClientSpellMods(player, true); }, 1ms);

    SaveState(player);

    if (cfg.announce)
        AnnounceState(player);
}

// What the client is told about spell modifiers.
//
// SMSG_SET_FLAT_SPELL_MODIFIER / _PCT_ carry a bit, an op and a total, and no
// spell family. Player::AddSpellMod totals every modifier on that bit whatever
// family it belongs to, and the client applies the total to the spells of ITS
// OWN class's family (ChrClasses.dbc spellfamily) carrying that bit. For a Hero
// that is wrong both ways: a warrior or mage talent lands on paladin spells
// that happen to share its bit -- Improved Fireball's bit 0 lands on Righteous
// Fury -- and moves their cost, cast time and cooldown in the client's own
// checks and tooltips while the server charges the real thing.
//
// So the core's packets are held back for a Hero (ClasslessServerScript) and
// this sends the totals the client can use: per bit, only modifiers whose spell
// is in the client's family. Those match what the server applies exactly,
// because the server matches on the family too. Every other family is the
// addon's job, from the server's own numbers (SC records).
namespace
{
    thread_local bool sendingClientSpellMods = false;

    uint32 ClientSpellModKey(SpellModType type, uint8 op, uint8 bit)
    {
        return (type == SPELLMOD_PCT ? 0x10000u : 0u) | (uint32(op) << 8) | bit;
    }
}

bool ClasslessMgr::IsSendingClientSpellMods()
{
    return sendingClientSpellMods;
}

void ClasslessMgr::QueueClientSpellModSync(Player* player)
{
    CharState* st = FindState(player);
    if (!st || st->clientSpellModSyncQueued)
        return;
    st->clientSpellModSyncQueued = true;
    player->m_Events.AddEventAtOffset([player]() { sClasslessMgr->SyncClientSpellMods(player, false); }, 1ms);
}

void ClasslessMgr::SyncClientSpellMods(Player* player, bool full)
{
    CharState* st = FindState(player);
    if (!st)
        return;
    st->clientSpellModSyncQueued = false;
    if (st->exempt || !cfg.enabled)
        return;

    ChrClassesEntry const* chrClass = sChrClassesStore.LookupEntry(player->getClass());
    uint32 const clientFamily = chrClass ? chrClass->spellfamily : 0;

    // `want` is what the client should hold; `core` is what Player::AddSpellMod
    // would have told it, so a full sync knows every bit it has to overwrite.
    std::unordered_map<uint32, int32> want, core;
    for (uint8 op = 0; op < MAX_SPELLMOD; ++op)
        for (SpellModifier const* mod : player->GetSpellModList(op))
        {
            SpellInfo const* owner = sSpellMgr->GetSpellInfo(mod->spellId);
            bool const reaches = owner && owner->SpellFamilyName == clientFamily;
            for (uint8 bit = 0; bit < 96; ++bit)
            {
                if (!(mod->mask[bit / 32] & (1u << (bit % 32))))
                    continue;
                uint32 const key = ClientSpellModKey(mod->type, op, bit);
                core[key] += mod->value;
                if (reaches)
                    want[key] += mod->value;
            }
        }

    std::set<uint32> keys;
    for (auto const& [key, value] : want)
        keys.insert(key);
    for (auto const& [key, value] : st->clientSpellMods)
        keys.insert(key);
    if (full)
        for (auto const& [key, value] : core)
            keys.insert(key);

    sendingClientSpellMods = true;
    for (uint32 key : keys)
    {
        auto const wantItr = want.find(key);
        int32 const value = wantItr != want.end() ? wantItr->second : 0;
        auto const hadItr = st->clientSpellMods.find(key);
        int32 const had = hadItr != st->clientSpellMods.end() ? hadItr->second : 0;
        if (!full && value == had)
            continue;
        WorldPacket data((key & 0x10000u) ? SMSG_SET_PCT_SPELL_MODIFIER : SMSG_SET_FLAT_SPELL_MODIFIER, 1 + 1 + 4);
        data << uint8(key & 0xFF);
        data << uint8((key >> 8) & 0xFF);
        data << int32(value);
        player->SendDirectMessage(&data);
    }
    sendingClientSpellMods = false;

    st->clientSpellMods.clear();
    for (auto const& [key, value] : want)
        if (value)
            st->clientSpellMods[key] = value;
}

// Put back the action buttons the core threw away.
//
// Player::_LoadActions checks every saved button against IsActionButtonDataValid
// while the character is still loading, and a spell button whose spell the
// character does not know AT THAT MOMENT is dropped and deleted from
// character_action at the next save. That moment is before this module has
// granted anything.
//
// Everything this module teaches at login arrives too late to save a button:
// a rank that comes with the level, a form kit, anything the unearned sweep
// takes and puts straight back. The spell returns, the button does not, and
// there is nothing on screen to explain it -- a Hero just finds Call Pet gone
// from their bar after every restart.
//
// The rows are still in character_action at this point, so read them back and
// restore each spell button the Hero really does know now. A button for a spell
// they genuinely lost is left alone, which is the correct outcome: those are the
// chassis spells the module took off them.
void ClasslessMgr::RestoreDroppedActionButtons(Player* player)
{
    QueryResult result = CharacterDatabase.Query(
        "SELECT button, action, type FROM character_action WHERE guid = {} AND spec = {}",
        player->GetGUID().GetCounter(), uint32(player->GetActiveSpec()));
    if (!result)
        return;

    uint32 restored = 0;
    do
    {
        Field* f = result->Fetch();
        uint8 button = f[0].Get<uint8>();
        uint32 action = f[1].Get<uint32>();
        uint8 type = f[2].Get<uint8>();

        if (type != ACTION_BUTTON_SPELL)
            continue;
        // GetActionButton answers nullptr for a button the load dropped, so
        // this is exactly "the core threw this one away"
        if (player->GetActionButton(button))
            continue;
        // and it only comes back if the spell is genuinely known again
        if (!player->HasSpell(action))
            continue;

        if (player->addActionButton(button, action, type))
            ++restored;
    } while (result->NextRow());

    if (!restored)
        return;

    // the bars were sent in SendInitialPacketsBeforeAddToMap, long before this
    player->SendInitialActionButtons();
    // INFO, not DEBUG: this only fires when something really was dropped, and
    // it is the one visible trace of a spell that went missing at load.
    LOG_INFO("module.classless",
             "mod-classless-wildcard: put back {} action button(s) for {} that the login spell check dropped",
             restored, player->GetName());
}

void ClasslessMgr::HandleLevelUp(Player* player, uint8 oldLevel)
{
    if (!cfg.enabled)
        return;

    CharState& st = GetState(player);
    if (st.exempt)
        return;

    // One push at the end covers the whole level, however many abilities an
    // archetype follow hands over on the way.
    GrantGuard bulk(_bulkCorrections);

    // Reaching the deadline level is itself the moment the default takes over.
    ApplyDefaultMode(player);

    uint8 newLevel = player->GetLevel();
    if (newLevel <= oldLevel && st.lastProcessedLevel >= newLevel)
        return;

    // Never pay for a level twice. A character that goes DOWN a level (a GM
    // command, a de-levelling script) used to have lastProcessedLevel dragged
    // down with it, so levelling back up handed out the same essence, rolls and
    // reroll charges all over again. Start above the highest level already
    // settled, whichever of the two that is.
    uint8 const from = std::max(oldLevel, st.lastProcessedLevel);
    for (uint8 lvl = from + 1; lvl <= newLevel; ++lvl)
    {
        if (st.mode == Mode::Classless && lvl >= cfg.essenceStartLevel)
            st.abilityEssence += cfg.abilityEssencePerLevel;
        if (st.mode == Mode::Classless && lvl >= cfg.talentEssenceStartLevel)
            st.talentEssence += cfg.talentEssencePerLevel;
        else if (st.mode == Mode::Wildcard && lvl >= cfg.wcRollStartLevel)
        {
            uint32 offset = lvl - cfg.wcRollStartLevel;
            if ((offset + cfg.wcTalentRollOffset) % cfg.wcTalentEveryLevels == 0)
                RollTalent(player);
            if (offset % cfg.wcAbilityEveryLevels == 0)
                RollAbility(player);
            // one grant per level gained, from the first scheduled roll onward
            st.rerolls += cfg.wcRerollsPerLevel;
        }


        // optional extra scroll faucet at level milestones (off by default)
        if (st.mode == Mode::Wildcard && cfg.wcFreeScrollEveryLevels
            && lvl % cfg.wcFreeScrollEveryLevels == 0 && cfg.wcFreeScrollCount)
        {
            if (player->AddItem(cfg.wcScrollItemId, cfg.wcFreeScrollCount))
                Msg(player, Acore::StringFormat("The Wildcard rewards your journey: {} |cff0070ddReroll Scroll{}|r.",
                    cfg.wcFreeScrollCount, cfg.wcFreeScrollCount > 1 ? "s" : ""));
        }
    }

    st.lastProcessedLevel = std::max(st.lastProcessedLevel, newLevel);
    UpdateAbilityRanks(player);
    GrantRidingSkill(player);
    GrantRuneforging(player);

    // A run ends the moment the cap is reached with a life in hand, and
    // Nemesis once its Vengeance is there as well.
    if (st.run && newLevel >= sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL))
    {
        if (RunGoalMet(st))
            EndRun(player, true);
        else
        {
            uint32 const left = cfg.nemesisVengeanceToFinish > st.nemesisVengeance
                ? cfg.nemesisVengeanceToFinish - st.nemesisVengeance : 0;
            Msg(player, Acore::StringFormat("|cffffd100Nemesis|r: level {} reached. Gain {} more Vengeance to finish.",
                uint32(newLevel), left));
        }
    }

    if (uint32 freed = ClearStaleLocks(player))
        Msg(player, Acore::StringFormat(
            "Your starting hand is over, so {} {} off. From here you reroll one "
            "ability at a time, and only the one you choose.",
            freed, freed == 1 ? "padlock comes" : "padlocks come"));

    if (st.mode == Mode::Classless && st.archetype)
    {
        FollowResult got = FollowArchetype(player);
        std::string name = ArchetypeName(st);
        if (!got.learned.empty())
            Msg(player, Acore::StringFormat("|cffffff00{}|r: learned {}.", name, JoinNames(got.learned)));
        if (got.talentRanks)
            Msg(player, Acore::StringFormat("|cffffff00{}|r: {} talent rank{} bought.", name,
                got.talentRanks, got.talentRanks == 1 ? "" : "s"));
        if (!got.stalled.empty())
            Msg(player, Acore::StringFormat("|cffffff00{}|r: {} is next and waits for Ability Essence.",
                name, JoinNames(got.stalled)));
    }
    SaveState(player);

    if (st.mode == Mode::Classless && newLevel >= cfg.essenceStartLevel && cfg.announce)
        Msg(player, Acore::StringFormat("You now have |cff00ff00{}|r Ability Essence and |cff00ff00{}|r Talent Essence.",
            st.abilityEssence, st.talentEssence));

    // Last, and unconditionally: base mana rose with the level, so every spell
    // priced as a percentage of it now costs more than the correction the addon
    // is holding. Nothing about the build has to have changed for the tooltip
    // to be wrong -- the level alone does it -- and UpdateAbilityRanks above
    // may also have handed over rank spells that have no correction yet.
    PushSpellCorrections(player);
}

bool ClasslessMgr::SetMode(Player* player, Mode mode, std::string* err)
{
    CharState& st = GetState(player);

    if (st.exempt)
    {
        if (err) *err = "This character is not a Hero.";
        return false;
    }

    if (st.mode == mode)
    {
        if (err) *err = "That is already your path.";
        return false;
    }

    if (st.mode != Mode::Unchosen || player->GetLevel() >= cfg.modeChoiceDeadline)
    {
        if (err) *err = st.mode != Mode::Unchosen
            ? std::string("Your path is locked in. A character keeps the path it chose.")
            : Acore::StringFormat("A path must be chosen before level {}.", cfg.modeChoiceDeadline);
        return false;
    }

    st.mode = mode;

    if (mode == Mode::Wildcard)
    {
        GrantGuard noReveal(_revealSuppress); // the starting hand UI shows these
        for (uint32 i = 0; i < cfg.wcStartingAbilities; ++i)
            RollAbility(player);
        Msg(player, Acore::StringFormat("The Wildcard has been drawn! You received random starting abilities. "
                    "Reroll them for free in /cw or at the Hero Advancement NPC until level {}.", cfg.wcFreeRerollLevel));
    }
    else
    {
        PayMissedEssence(st, cfg, player->GetLevel());
        Msg(player, Acore::StringFormat("Classless path chosen. You have |cff00ff00{}|r Ability Essence to spend.", st.abilityEssence));
    }

    SaveState(player);
    return true;
}

void ClasslessMgr::AnnounceState(Player* player)
{
    CharState& st = GetState(player);
    if (st.mode == Mode::Classless)
        Msg(player, Acore::StringFormat(
            "Classless Hero. Abilities: {}, talents: {}, Ability Essence: |cff00ff00{}|r, Talent Essence: |cff00ff00{}|r.",
            st.abilities.size(), st.talents.size(), st.abilityEssence, st.talentEssence));
    else if (st.mode == Mode::Wildcard)
        Msg(player, Acore::StringFormat(
            "Wildcard Hero. Abilities: {}, talents: {}. Reroll charges: |cff00ff00{}|r.",
            st.abilities.size(), st.talents.size(), st.rerolls));
}

// -------------------------------------------------------------------------
// Grant / remove internals
// -------------------------------------------------------------------------

namespace
{
    // Point the action buttons on one spell at another. The client moves its
    // own on SMSG_SUPERCEDED_SPELL; these are the server's copy, which the next
    // login would otherwise drop as a spell the character does not know. The
    // other talent spec's buttons are not loaded, so they are moved in the table.
    void MoveActionButtons(Player* player, uint32 from, uint32 to)
    {
        for (uint8 button = 0; button < MAX_ACTION_BUTTONS; ++button)
            if (ActionButton const* ab = player->GetActionButton(button))
                if (ab->GetType() == ACTION_BUTTON_SPELL && ab->GetAction() == from)
                    player->addActionButton(button, to, ACTION_BUTTON_SPELL);
        CharacterDatabase.Execute(
            "UPDATE character_action SET action = {} WHERE guid = {} AND spec <> {} AND type = {} AND action = {}",
            to, player->GetGUID().GetCounter(), uint32(player->GetActiveSpec()), uint32(ACTION_BUTTON_SPELL), from);
    }
}

void ClasslessMgr::RetireLowRanks(Player* player, AbilityEntry const& e)
{
    if (!e.lowRanks || e.ranks.size() <= e.lowRanks)
        return;
    uint32 lowTop = 0, stockTop = 0;
    for (size_t i = 0; i < e.ranks.size(); ++i)
    {
        if (!player->HasSpell(e.ranks[i]))
            continue;
        if (i < e.lowRanks)
            lowTop = e.ranks[i];
        else
            stockTop = e.ranks[i];
    }
    if (!stockTop || !lowTop)
        return;

    // the stock chain is not the low one, so learning it superseded nothing
    WorldPacket data(SMSG_SUPERCEDED_SPELL, 4 + 4);
    data << uint32(lowTop);
    data << uint32(stockTop);
    player->SendDirectMessage(&data);
    for (size_t i = e.lowRanks; i-- > 0;)
        if (player->HasSpell(e.ranks[i]))
        {
            MoveActionButtons(player, e.ranks[i], stockTop);
            player->removeSpell(e.ranks[i], SPEC_MASK_ALL, false);
        }
}

void ClasslessMgr::GrantAbilityInternal(Player* player, AbilityEntry const& e, GrantSource source, bool persist,
                                        bool announce)
{
    GrantGuard guard(_applyingGrant);
    CharState& st = GetState(player);

    OwnedAbility owned;
    owned.source = source;
    st.abilities[e.firstSpellId] = owned;

    // learn rank 1 always, higher ranks as level allows
    uint8 level = player->GetLevel();
    for (size_t i = 0; i < e.ranks.size(); ++i)
        if (RankTaught(e, i, level))
            if (!player->HasSpell(e.ranks[i]))
                player->learnSpell(e.ranks[i]);
    RetireLowRanks(player, e);

    if (persist)
        CharacterDatabase.Execute(
            "REPLACE INTO cw_char_abilities (guid, first_spell, source, locked) VALUES ({}, {}, {}, 0)",
            player->GetGUID().GetCounter(), e.firstSpellId, uint32(source));

    if (announce && !_revealSuppress)
        Msg(player, Acore::StringFormat("You gained the ability {}{}|r ({}).",
            RarityColor(e.rarity), SpellName(e.firstSpellId), RarityName(e.rarity)));

    GrantFormKit(player, e);
    GrantRequiredForm(player, e);
    // a newly gained spell needs its tab straight away, not at next login
    SyncSpellbookTabs(player);
    // and its corrected numbers, for the same reason. A spell bought AFTER the
    // talent that modifies it had no correction at all until the next login, so
    // its tooltip drew the client's own figure -- which is the one number the
    // client cannot work out for a talent outside its class.
    PushCorrectionsUnlessBulk(player);

    // Learning one spell can hand over a whole starter set. Player::addSpell
    // calls LearnDefaultSkill for the spell's own skill line when that line
    // says AcquireMethod 2, and the SetSkill behind it fires
    // learnSkillRewardedSpells, which teaches every AcquireMethod 1/2 spell on
    // the line. Holy Light and Seal of Righteousness are both AcquireMethod 2
    // on line 594, so a Hero who rolls Holy Light is handed Seal of
    // Righteousness with it.
}

// Some abilities do nothing on their own: a Hero who draws Bear Form without
// Maul has shapeshifted into a creature that cannot attack, one who draws
// Defensive Stance without Taunt has a stance with no reason to use it, and one
// who draws Tame Beast without Call Pet has a pet they cannot summon. Where the
// class system hands these out together, so does this -- free, and the moment
// the first one lands.
//
// Nothing here is form-specific; cw_form_kits is a plain table of spell pairs
// and either side can be any spell.
void ClasslessMgr::GrantFormKit(Player* player, AbilityEntry const& form)
{
    // Match on every rank, not just the first: Bear Form is 5487 and Dire Bear
    // Form 9634, and either one arriving should hand over the same kit.
    GrantKit(player, form.ranks, form.firstSpellId);
}

// A talent has the same problem and no ability line to hang a kit on. Summon
// Felguard spends a Soul Shard, and Bestial Wrath, Demonic Empowerment and
// Ghoul Frenzy each need something out to use them on -- so a Hero could roll
// one and hold a talent that could never fire. Rank spells are matched the same
// way an ability's ranks are, so a row can name any rank of the talent.
void ClasslessMgr::GrantTalentKit(Player* player, TalentPoolEntry const& t)
{
    std::vector<uint32> ranks;
    for (uint8 r = 0; r < t.maxRank && r < t.rankSpells.size(); ++r)
        if (t.rankSpells[r])
            ranks.push_back(t.rankSpells[r]);
    if (ranks.empty())
        return;
    GrantKit(player, ranks, ranks.front());
}

void ClasslessMgr::GrantKit(Player* player, std::vector<uint32> const& ownedSpells, uint32 ownerSpellId)
{
    if (!cfg.formKitsEnable || _formKits.empty() || _grantingKit)
        return;

    std::vector<uint32> kit;
    for (uint32 rankSpell : ownedSpells)
    {
        auto itr = _formKits.find(rankSpell);
        if (itr == _formKits.end())
            continue;
        for (uint32 spellId : itr->second)
            if (std::find(kit.begin(), kit.end(), spellId) == kit.end())
                kit.push_back(spellId);
    }
    if (kit.empty())
        return;

    GrantGuard guard(_grantingKit);
    std::vector<std::string> gained;

    for (uint32 spellId : kit)
    {
        // Prefer granting it as a real owned ability so it shows up in My
        // Build, survives a relog and is excluded from future rolls like
        // anything else the Hero owns. A kit spell that is not in the library
        // (disabled by an override, say) is simply taught.
        if (AbilityEntry const* companion = FindAbilityBySpell(spellId))
        {
            // re-read the state each time: the grant below writes to it
            if (GetState(player).abilities.count(companion->firstSpellId))
                continue;
            GrantAbilityInternal(player, *companion, GrantSource::Companion, true, false);
            gained.push_back(SpellName(companion->firstSpellId));
        }
        else if (!player->HasSpell(spellId))
        {
            player->learnSpell(spellId);
            gained.push_back(SpellName(spellId));
        }
    }

    if (gained.empty())
        return;

    if (_revealSuppress)
        return;   // a whole hand is being dealt; the hand screen speaks for it

    std::string list = gained[0];
    for (size_t i = 1; i < gained.size(); ++i)
        list += (i + 1 == gained.size() ? " and " : ", ") + gained[i];
    Msg(player, Acore::StringFormat("{} comes with {}, yours to use straight away.",
        SpellName(ownerSpellId), list));
}

// Is this free extra still earning its place?
//
// Only abilities the Hero EARNED count as a reason to keep one, never another
// companion. Otherwise a stance and the ability that came with it would vouch
// for each other and neither could ever leave.
bool ClasslessMgr::IsCompanionJustified(CharState const& st, AbilityEntry const& e) const
{
    // Which forms does this ability put the Hero into? A line can grant more
    // than one -- Bear Form is form 5 and its rank 2, Dire Bear Form, is form
    // 8 -- so collect them all rather than stopping at the first.
    uint64 grantsForms = 0;
    for (auto const& [form, formSpell] : _formSpells)
        if (std::find(e.ranks.begin(), e.ranks.end(), formSpell) != e.ranks.end())
            grantsForms |= uint64(1) << (form - 1);

    // A talent can bring a companion in too -- a kit, or the form it is locked
    // to -- and a talent is always earned, since there is no such thing as a
    // companion talent. So owning one keeps what it brought alive, exactly as
    // an earned ability does below.
    for (auto const& [talentId, rank] : st.talents)
    {
        TalentPoolEntry const* t = GetTalent(talentId);
        if (!t)
            continue;

        if (grantsForms && t->rankSpells[0])
            if (SpellInfo const* info = sSpellMgr->GetSpellInfo(t->rankSpells[0]))
                if ((info->Stances & grantsForms)
                    && !info->HasAttribute(SPELL_ATTR2_ALLOW_WHILE_NOT_SHAPESHIFTED))
                    return true;

        for (uint8 r = 0; r < t->maxRank && r < t->rankSpells.size(); ++r)
        {
            auto itr = _formKits.find(t->rankSpells[r]);
            if (itr == _formKits.end())
                continue;
            for (uint32 kitSpell : itr->second)
                if (std::find(e.ranks.begin(), e.ranks.end(), kitSpell) != e.ranks.end())
                    return true;
        }
    }

    for (auto const& [ownedFirst, owned] : st.abilities)
    {
        if (owned.source == GrantSource::Companion || ownedFirst == e.firstSpellId)
            continue;
        AbilityEntry const* owner = GetAbility(ownedFirst);
        if (!owner)
            continue;

        // the form it grants is one something owned cannot be used outside of
        if (grantsForms)
            if (SpellInfo const* info = sSpellMgr->GetSpellInfo(owner->firstSpellId))
                if ((info->Stances & grantsForms)
                    && !info->HasAttribute(SPELL_ATTR2_ALLOW_WHILE_NOT_SHAPESHIFTED))
                    return true;

        // or it is part of the starter kit of an ability still owned
        for (uint32 rankSpell : owner->ranks)
        {
            auto itr = _formKits.find(rankSpell);
            if (itr == _formKits.end())
                continue;
            for (uint32 kitSpell : itr->second)
                if (std::find(e.ranks.begin(), e.ranks.end(), kitSpell) != e.ranks.end())
                    return true;
        }
    }
    return false;
}

uint32 ClasslessMgr::ClearStaleLocks(Player* player)
{
    if (player->GetLevel() < cfg.wcFreeRerollLevel)
        return 0;

    CharState& st = GetState(player);
    uint32 cleared = 0;
    for (auto& [firstSpell, owned] : st.abilities)
        if (owned.locked)
        {
            owned.locked = false;
            ++cleared;
        }

    if (cleared)
        CharacterDatabase.Execute("UPDATE cw_char_abilities SET locked = 0 WHERE guid = {}",
                                  player->GetGUID().GetCounter());
    return cleared;
}

uint32 ClasslessMgr::PruneCompanions(Player* player)
{
    CharState& st = GetState(player);

    std::vector<uint32> drop;
    for (auto const& [firstSpell, owned] : st.abilities)
        if (owned.source == GrantSource::Companion)
            if (AbilityEntry const* e = GetAbility(firstSpell))
                if (!IsCompanionJustified(st, *e))
                    drop.push_back(firstSpell);

    for (uint32 firstSpell : drop)
        if (AbilityEntry const* e = GetAbility(firstSpell))
        {
            RemoveAbilityInternal(player, *e);
            Msg(player, Acore::StringFormat("{} came free with an ability you no longer have, so it goes too.",
                SpellName(firstSpell)));
        }
    return uint32(drop.size());
}

// Passives the class system hands its own members with a skill line and a Hero
// never receives. Player::learnSkillRewardedSpells checks each row's ClassMask
// against the real class, the chassis is a Paladin, and none of these is on a
// trainer list -- so a Hero who owns the ability they belong to plays it
// without them, and nothing says so.
//
// Kept to passives that change how an owned spell works. Rogue Passive (a flat
// threat cut) is class identity rather than part of any ability; Improved
// Barkskin's passive is cast by the core itself when the talent is held; and
// Defiance Expertise Passive belongs to a talent 3.3.5a no longer has.
namespace
{
    constexpr uint32 CLASS_PASSIVES[] =
    {
        61455,  // Runic Focus: Death Knight spells crit for double
        71761,  // Deep Freeze Immunity State: Deep Freeze damages stun-immune targets
        75461,  // Flame Shock Passive: Flame Shock's damage over time can crit
        58284,  // Chaos Bolt Passive: Chaos Bolt goes through absorbs
        75445,  // Demonic Immolate: Immolate's damage over time can crit
        32215,  // Victorious State: a kill worth experience or honor allows Victory Rush
    };
}

// Which owned spells need each passive, from the passive's own spell data: the
// class mask on its effects, or its spell_proc mask when the effects carry
// none (Deep Freeze Immunity State is a proc and keeps its mask there). Read
// rather than listed, so the elemental variants -- separate library lines
// that carry their base's family flags -- are covered with their bases.
//
// A passive that names no spells at all may still switch on a state: Victorious
// State procs Victorious on a kill, Victorious sets the Victory Rush aura
// state, and Victory Rush asks for that state before it can be cast. Its
// owners are the spells that ask for the state its triggered spell sets.
void ClasslessMgr::BuildClassPassives()
{
    _classPassiveOwners.clear();

    for (uint32 passiveId : CLASS_PASSIVES)
    {
        SpellInfo const* passive = sSpellMgr->GetSpellInfo(passiveId);
        if (!passive)
        {
            LOG_WARN("module.classless", "mod-classless-wildcard: class passive {} does not exist", passiveId);
            continue;
        }
        // A realm that opens the pool to every class spell can make one of
        // these a card. Then the library owns it, and StripUnearnedSpells
        // would take back every copy this handed out.
        if (FindAbilityBySpell(passiveId))
            continue;

        flag96 reaches;
        for (SpellEffectInfo const& eff : passive->GetEffects())
            reaches |= eff.SpellClassMask;
        if (!reaches)
            if (SpellProcEntry const* proc = sSpellMgr->GetSpellProcEntry(passiveId))
                reaches = proc->SpellFamilyMask;
        AuraStateType state = AURA_STATE_NONE;
        if (!reaches)
            for (SpellEffectInfo const& eff : passive->GetEffects())
                if (SpellInfo const* triggered = sSpellMgr->GetSpellInfo(eff.TriggerSpell))
                    if (triggered->GetAuraState() != AURA_STATE_NONE)
                        state = triggered->GetAuraState();
        if (!reaches && state == AURA_STATE_NONE)
        {
            LOG_WARN("module.classless",
                     "mod-classless-wildcard: class passive {} names no spells it affects, skipped", passiveId);
            continue;
        }

        auto needs = [&](uint32 spellId)
        {
            SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId);
            if (!info)
                return false;
            if (state != AURA_STATE_NONE)
                return info->CasterAuraState == uint32(state);
            return info->SpellFamilyName == passive->SpellFamilyName
                && (info->SpellFamilyFlags & reaches);
        };

        std::unordered_set<uint32>& owners = _classPassiveOwners[passiveId];
        for (auto const& [firstSpell, e] : _abilities)
            for (uint32 rank : e.ranks)
                if (needs(rank))
                    owners.insert(rank);
        for (auto const& [talentId, t] : _talents)
            for (uint8 r = 0; r < t.maxRank && r < t.rankSpells.size(); ++r)
                if (t.rankSpells[r] && needs(t.rankSpells[r]))
                    owners.insert(t.rankSpells[r]);

        if (owners.empty())
            _classPassiveOwners.erase(passiveId);
    }

    LOG_INFO("module.classless", "mod-classless-wildcard: {} class passives tied to library spells",
             _classPassiveOwners.size());
}

// Silent both ways: these are the class's own plumbing, and the spell they
// serve is what the Hero sees. Removing is safe because a Hero cannot hold one
// any other way -- each is masked to a class the chassis is not.
void ClasslessMgr::SyncClassPassives(Player* player)
{
    if (_classPassiveOwners.empty())
        return;
    CharState& st = GetState(player);
    if (st.exempt)
        return;

    std::unordered_set<uint32> owned;
    for (auto const& [firstSpell, o] : st.abilities)
        if (AbilityEntry const* e = GetAbility(firstSpell))
            owned.insert(e->ranks.begin(), e->ranks.end());
    for (auto const& [talentId, rank] : st.talents)
        if (TalentPoolEntry const* t = GetTalent(talentId))
            for (uint8 r = 0; r < rank && r < t->rankSpells.size(); ++r)
                if (t->rankSpells[r])
                    owned.insert(t->rankSpells[r]);

    GrantGuard guard(_applyingGrant);
    for (auto const& [passiveId, owners] : _classPassiveOwners)
    {
        bool needed = false;
        for (uint32 spellId : owned)
            if (owners.count(spellId))
            {
                needed = true;
                break;
            }
        if (needed && !player->HasSpell(passiveId))
            player->learnSpell(passiveId);
        else if (!needed && player->HasSpell(passiveId))
            player->removeSpell(passiveId, SPEC_MASK_ALL, false);
    }
}

// Repair a build whose stance the library could not offer, and any build made
// before that was fixed. GrantRequiredForm does nothing when the Hero can
// already use the ability, so this is safe to run at every login.
void ClasslessMgr::SyncRequiredForms(Player* player)
{
    if (!cfg.formKitsEnable)
        return;

    CharState& st = GetState(player);
    std::vector<uint32> earned;
    for (auto const& [firstSpell, owned] : st.abilities)
        if (owned.source != GrantSource::Companion)
            earned.push_back(firstSpell);

    for (uint32 firstSpell : earned)
        if (AbilityEntry const* e = GetAbility(firstSpell))
            GrantRequiredForm(player, *e, false);   // a catch-up pass, not news

    // The kits get the same catch-up. A pair added to cw_form_kits after a
    // Hero was built would otherwise never reach them: kits only fire when
    // something is gained, and they already own it. That is how a character
    // ends up holding Summon Voidwalker with no Drain Soul to make a shard
    // with. Runs for talents too, since those carry kits now.
    //
    // Cheap on every login after the first: the kit skips whatever is already
    // owned and says nothing when it hands over nothing.
    for (uint32 firstSpell : earned)
        if (AbilityEntry const* e = GetAbility(firstSpell))
            GrantFormKit(player, *e);
    std::vector<uint32> talents;
    for (auto const& [talentId, rank] : st.talents)
        talents.push_back(talentId);
    for (uint32 talentId : talents)
        if (TalentPoolEntry const* t = GetTalent(talentId))
        {
            GrantTalentKit(player, *t);
            GrantTalentRequiredForm(player, *t, false);
        }
}

// A pet is a creature standing in the world, not an aura, so losing Summon Imp
// left the imp out for good, following a Hero who could never call it back.
// Anything out that the Hero can no longer summon is sent home.
//
// A tamed beast is the exception, and reading UNIT_CREATED_BY_SPELL for one
// is a trap. The spell it records is the spell that CREATED the pet, and that
// is never the spell the Hero learned: "Tame Beast" 1515 is only the channel,
// while the tame itself is SPELL_EFFECT_TAMECREATURE (55) on a second, hidden
// "Tame Beast" -- 13481 -- that no player ever knows. Unit::InitTamedPet
// stamps that one, so every freshly tamed beast was sent home the moment it
// arrived, blaming a spell nobody could own.
//
// What a beast actually needs is Call Pet, which is also the id EffectSummonPet
// writes once the beast has been put away and called back. So ask for that in
// both cases, and for a realm running without form kits (where Call Pet never
// arrives) accept the line that would have handed it over.
//
// PET_SAVE_NOT_IN_SLOT is what Dismiss Pet uses: the beast is put away, not
// destroyed, so rolling Tame Beast again calls the same one back.
//
// Totems and guardians stand in the world the same way, and a reroll that took
// Stoneskin Totem left the totem planted for its full duration. Each records
// the spell that summoned it in UNIT_CREATED_BY_SPELL, so one is sent home when
// that spell is one the module hands out and the Hero no longer knows any rank
// of it. A summon from anything else (an item, a quest, a spell the module
// never grants) is left alone.
void ClasslessMgr::DismissOrphanedSummons(Player* player)
{
    auto orphaned = [&](Unit const* summon)
    {
        uint32 const spellId = summon->GetUInt32Value(UNIT_CREATED_BY_SPELL);
        if (!spellId || player->HasSpell(spellId))
            return false;
        // a totem from a lower rank stays while the Hero holds any rank of its line
        if (AbilityEntry const* e = FindAbilityBySpell(spellId))
            return std::none_of(e->ranks.begin(), e->ranks.end(),
                [player](uint32 rank) { return rank && player->HasSpell(rank); });
        if (_skillLearnedClassSpells.count(spellId))
            return true;
        for (auto const& [talentId, t] : _talents)
            for (uint8 r = 0; r < t.maxRank; ++r)
                if (t.rankSpells[r] == spellId)
                    return true;
        return false;
    };

    // collected first: UnSummon takes the summon out of m_Controlled
    std::vector<TempSummon*> gone;
    for (uint8 slot = SUMMON_SLOT_TOTEM_FIRE; slot < MAX_TOTEM_SLOT && player->IsInWorld(); ++slot)
        if (player->m_SummonSlot[slot])
            if (Creature* totem = player->GetMap()->GetCreature(player->m_SummonSlot[slot]))
                if (totem->IsTotem() && orphaned(totem))
                    gone.push_back(totem->ToTempSummon());
    for (Unit* controlled : player->m_Controlled)
        if (controlled->IsSummon() && !controlled->IsPet() && !controlled->IsTotem() && orphaned(controlled))
            gone.push_back(controlled->ToTempSummon());
    for (TempSummon* summon : gone)
        if (summon)
            summon->UnSummon();

    Pet* pet = player->GetPet();
    if (!pet)
        return;

    uint32 needed = pet->GetUInt32Value(UNIT_CREATED_BY_SPELL);
    if (pet->getPetType() == HUNTER_PET)
    {
        if (player->HasSpell(cfg.callPetSpell))
            return;
        for (auto const& [kitOwner, kit] : _formKits)
            if (std::find(kit.begin(), kit.end(), cfg.callPetSpell) != kit.end()
                && player->HasSpell(kitOwner))
                return;
        needed = cfg.callPetSpell;   // name the spell they would actually need
    }
    if (!needed || player->HasSpell(needed))
        return;

    Msg(player, Acore::StringFormat("{} is dismissed: you no longer know {}.",
        pet->GetName(), SpellName(needed)));
    pet->Remove(PET_SAVE_NOT_IN_SLOT);
}

// A class tool is the one requirement a Hero can never meet. Stoneskin Totem
// asks for an Earth Totem, which is handed to shamans and to nobody else, so
// the spell arrives permanently unusable however it was earned. The tool is
// class identity rather than balance, so it comes off every spell in the
// library, in both columns the game reads: a named item (Totem) and a tool
// category (TotemCategory). Reagents stay, because those are vendor goods
// anyone can buy. The client patch clears the same two columns, except a
// totem's elemental category when it also patches Wow.exe: the totem bar sorts
// totems by it, and the exe reads those categories as carried.
void ClasslessMgr::StripSpellTools()
{
    // Not optional. The client patch clears the same two columns, so a server
    // that kept them would disagree with every client on the realm: the
    // tooltip would show no "Tools:" line and the client would send the cast,
    // and the server would refuse it.
    uint32 cleared = 0;
    auto strip = [&cleared](uint32 spellId)
    {
        SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId);
        if (!info)
            return;
        if (!info->Totem[0] && !info->Totem[1] && !info->TotemCategory[0] && !info->TotemCategory[1])
            return;
        SpellInfo* editable = const_cast<SpellInfo*>(info);
        editable->Totem.fill(0);
        editable->TotemCategory.fill(0);
        ++cleared;
    };

    for (auto const& [firstSpell, e] : _abilities)
        for (uint32 rankSpell : e.ranks)
            strip(rankSpell);
    for (auto const& [talentId, t] : _talents)
        for (uint8 r = 0; r < t.maxRank; ++r)
            if (t.rankSpells[r])
                strip(t.rankSpells[r]);

    LOG_INFO("module.classless", "mod-classless-wildcard: tool requirement cleared from {} spells", cleared);
}

// The shaman's elemental totems (Earth, Fire, Water and Air Totem) are quest
// rewards any Hero can earn, and carry ITEM_FLAG_NO_USER_DESTROY, so once
// taken they could never leave the bags. Nothing needs them now:
// StripSpellTools takes the tool off every spell, and the client patch reads
// the totem categories as carried. What is left is Relic of the Earthen Ring,
// which takes all four for a relic that counts as each. So the flag comes off
// and the player chooses: keep them for the relic, or destroy them.
//
// Found by what they are rather than by id: an item that is not equipped (so
// not a relic) whose tool category is a shaman totem's, and that cannot be
// destroyed. Without that last test three unrelated items whose data carries a
// totem category would be caught too (a recipe, a glyph, Indalamar's Holy Hand
// Grenade). In 3.3.5 this finds exactly the four totems. In memory only, like
// StripSpellTools, so removing the module puts the flag back.
void ClasslessMgr::FreeTotemItems()
{
    if (!_freedTotemItems.empty())
        return;     // done already: the flag is gone, so the test below would find nothing
    for (ItemTemplate* proto : *sObjectMgr->GetItemTemplateStoreFast())
    {
        if (!proto || !proto->TotemCategory || proto->InventoryType != INVTYPE_NON_EQUIP
            || !proto->HasFlag(ITEM_FLAG_NO_USER_DESTROY))
            continue;
        TotemCategoryEntry const* category = sTotemCategoryStore.LookupEntry(proto->TotemCategory);
        if (!category || category->categoryType != TOTEM_CATEGORY_TYPE_TOTEM)
            continue;
        proto->Flags = ItemFlags(proto->Flags & ~ITEM_FLAG_NO_USER_DESTROY);
        _freedTotemItems.push_back(proto->ItemId);
    }

    LOG_INFO("module.classless", "mod-classless-wildcard: {} shaman totem item(s) can be destroyed",
             _freedTotemItems.size());
}

// The client checks ITEM_FLAG_NO_USER_DESTROY itself, from its cached copy of
// the item (CGGameUI::DeleteCursorItem), and keeps that copy across sessions,
// so a player who saw a totem before FreeTotemItems keeps being told it
// cannot be destroyed. An item record the server sends replaces the cached
// one whether or not the client asked, so each login sends the totems' again,
// through the core's own query handler.
void ClasslessMgr::SendTotemItems(Player* player) const
{
    for (uint32 entry : _freedTotemItems)
    {
        WorldPacket query(CMSG_ITEM_QUERY_SINGLE, 4);
        query << entry;
        player->GetSession()->HandleItemQuerySingleOpcode(query);
    }
}

// Overpower, taken off combo points.
//
// "Only useable after the target dodges" is built from a combo point in the
// stock game: the core hands a warrior one on the dodging target and starts a
// five-second timer that clears every combo point, and Overpower carries
// SPELL_ATTR1_FINISHING_MOVE_DAMAGE, so it needs a combo point and spends them
// all. The client lights the button the same way. A Hero who also owns a rogue
// or cat builder shares that one pool: Sinister Strike's points lit Overpower
// with no dodge at all, Overpower then spent every point, and an Eviscerate
// closed the Overpower window (issue 19).
//
// So Overpower gets a gate of its own, an aura state, the same way Revenge
// waits on AURA_STATE_DEFENSE. The finishing-move flag comes off, so it neither
// needs nor spends combo points, and OVERPOWER_AURA_STATE becomes its caster
// aura state. The player script opens that state on a dodge (it is told of
// one through the CLASS_CONTEXT_ABILITY_REACTIVE warrior question) and the
// core's CheckCast does the rest. Taste for Blood still works: its aura (262,
// SPELL_AURA_ABILITY_IGNORE_AURASTATE) lifts an aura state the same way it
// lifted the combo point, in Unit::HasAuraState and in the client.
//
// Library Overpowers only: the four stock ranks and the elemental variants.
// NPC copies of Overpower carry the same class bit and keep their stock combo
// point, since a creature of class warrior still gets one on a dodge.
void ClasslessMgr::GateOverpowerOnDodge()
{
    static constexpr uint32 OVERPOWER_FAMILY_FLAG = 0x00000004;   // Spell.dbc column 209

    // The state is only safe while nothing else uses it. Stock data never has,
    // but a realm's spell_dbc rows from another module could: say so loudly
    // rather than let Overpower share a gate with something unrelated.
    for (uint32 id = 0; id < sSpellMgr->GetSpellInfoStoreSize(); ++id)
        if (SpellInfo const* info = sSpellMgr->GetSpellInfo(id))
            if (info->CasterAuraState == OVERPOWER_AURA_STATE || info->TargetAuraState == OVERPOWER_AURA_STATE
                || info->CasterAuraStateNot == OVERPOWER_AURA_STATE || info->TargetAuraStateNot == OVERPOWER_AURA_STATE)
                LOG_ERROR("module.classless", "mod-classless-wildcard: spell {} already uses aura state {}, which "
                          "Overpower relies on being unused; that spell will see Overpower's window",
                          id, OVERPOWER_AURA_STATE);

    _overpowerSpells.clear();
    for (auto const& [firstSpell, e] : _abilities)
        for (uint32 rankSpell : e.ranks)
        {
            SpellInfo const* info = sSpellMgr->GetSpellInfo(rankSpell);
            if (!info || info->SpellFamilyName != SPELLFAMILY_WARRIOR
                || !(info->SpellFamilyFlags[0] & OVERPOWER_FAMILY_FLAG))
                continue;
            SpellInfo* editable = const_cast<SpellInfo*>(info);
            editable->AttributesEx &= ~uint32(SPELL_ATTR1_FINISHING_MOVE_DAMAGE);
            editable->CasterAuraState = OVERPOWER_AURA_STATE;
            _overpowerSpells.push_back(rankSpell);
        }
    LOG_INFO("module.classless", "mod-classless-wildcard: {} Overpower spells open on a dodge, not on combo points",
             _overpowerSpells.size());
}

// The nemesis mark (NEMESIS_TRACK_SPELL): the minimap dot for its Hero, set by
// the stalked aura, and the arrow over its head, which SendNemesisMark shows
// its Hero alone. Passive, the aura is never sent to any client
// (Aura::CanBeSentToClient). A realm whose data has changed that spell gets
// no mark at all, rather than whatever the spell has become.
void ClasslessMgr::PrepareNemesisTrack()
{
    _nemesisTrackReady = false;
    SpellInfo const* info = sSpellMgr->GetSpellInfo(NEMESIS_TRACK_SPELL);
    bool lone = info != nullptr;
    for (uint8 i = 0; lone && i < MAX_SPELL_EFFECTS; ++i)
        lone = i == 0 ? info->Effects[i].Effect == SPELL_EFFECT_APPLY_AURA
                        && info->Effects[i].ApplyAuraName == SPELL_AURA_MOD_STALKED
                      : !info->Effects[i].Effect;
    if (!lone)
    {
        LOG_ERROR("module.classless", "mod-classless-wildcard: spell {} is not a lone stalked aura; nemeses "
                  "will not show on the minimap", NEMESIS_TRACK_SPELL);
        return;
    }
    const_cast<SpellInfo*>(info)->Attributes |= SPELL_ATTR0_PASSIVE;
    _nemesisTrackReady = true;
}

// General talents, across classes.
//
// A talent's spell modifier reaches a spell only when the spell is in the
// talent's own family and carries one of its class bits (SpellInfo::IsAffected),
// so Fire Power never touched a warlock's Immolate or a Fiery Heroic Strike,
// and Impale never touched a rogue's strike. On a classless realm a talent
// that improves ALL of its class's abilities of one kind should improve every
// Hero ability of that kind. gen_talent_reach.py works out which talent effects
// are general and which abilities of other classes match their kind, and
// writes them to cw_talent_reach; the client patch reads the same run's cost
// and cooldown entries for its floors.
//
// Applied through the core's own check: SpellInfo::IsAffectedBySpellMod asks
// OnIsAffectedBySpellModCheck before matching family and bits, and a script
// answering "affected" there makes the talent's OWN modifier apply to the spell
// (ClasslessTalentReachScript). Nothing is added to the player, so there is
// nothing to keep in step: the talent's rank, its charges and its removal are
// the core's as always.
void ClasslessMgr::LoadTalentReach()
{
    _talentReach.clear();
    QueryResult result = WorldDatabase.Query("SELECT talent_spell, effect, target_spell FROM cw_talent_reach");
    if (!result)
    {
        LOG_WARN("module.classless", "mod-classless-wildcard: cw_talent_reach is empty or missing; "
                 "class talents reach only their own class's abilities (apply data/sql/db-world/cw_talent_reach.sql)");
        return;
    }

    // first rank -> operation -> targets
    std::unordered_map<uint32, std::unordered_map<uint8, std::unordered_set<uint32>>> byFirst;
    uint32 rows = 0, skipped = 0, outsidePool = 0;
    do
    {
        Field* f = result->Fetch();
        uint32 const talent = f[0].Get<uint32>();
        uint8 const effect = f[1].Get<uint8>();
        uint32 const target = f[2].Get<uint32>();
        SpellInfo const* info = sSpellMgr->GetSpellInfo(talent);
        if (!info || effect >= MAX_SPELL_EFFECTS || !sSpellMgr->GetSpellInfo(target))
        {
            ++skipped;
            continue;
        }
        // Only abilities this realm's pool actually offers. The generator
        // builds the pool from the default conf; a realm that turns Death
        // Knight abilities or racials off, excludes spells or disables an
        // override has a narrower one, and its own settings win.
        if (!FindAbilityBySpell(target))
        {
            ++outsidePool;
            continue;
        }
        AuraType const aura = info->Effects[effect].ApplyAuraName;
        if (aura != SPELL_AURA_ADD_FLAT_MODIFIER && aura != SPELL_AURA_ADD_PCT_MODIFIER)
        {
            ++skipped;
            continue;
        }
        byFirst[talent][uint8(info->Effects[effect].MiscValue)].insert(target);
        ++rows;
    } while (result->NextRow());

    // Every rank reaches what rank 1 does: the ranks differ in value, not in
    // what they name, and the modifier carries the rank's own spell id.
    for (auto const& [first, ops] : byFirst)
    {
        uint32 rank = first;
        for (uint8 guard = 0; rank && guard < 16; ++guard)
        {
            _talentReach[rank] = ops;
            rank = sSpellMgr->GetNextSpellInChain(rank);
        }
    }

    LOG_INFO("module.classless", "mod-classless-wildcard: {} general talents reach other classes' abilities "
             "({} talent ranks, {} rows, {} outside this realm's pool, {} skipped)",
             byFirst.size(), _talentReach.size(), rows, outsidePool, skipped);
}

bool ClasslessMgr::TalentReaches(uint32 talentSpell, uint8 op, uint32 target) const
{
    auto const talent = _talentReach.find(talentSpell);
    if (talent == _talentReach.end())
        return false;
    auto const ops = talent->second.find(op);
    return ops != talent->second.end() && ops->second.count(target);
}

bool ClasslessMgr::OwnsOverpower(Player const* player) const
{
    for (uint32 id : _overpowerSpells)
        if (player->HasSpell(id))
            return true;
    return false;
}

void ClasslessMgr::OpenOverpowerWindow(Player* player)
{
    CharState* st = FindState(player);
    if (!st)
        return;
    uint32 const until = uint32(GameTime::GetGameTimeMS().count()) + OVERPOWER_WINDOW_MS;
    // the same dodge reported again in the same tick (once per equipped item,
    // and by the class question as well): already open until then
    if (st->overpowerUntil == until && player->HasAuraState(AuraStateType(OVERPOWER_AURA_STATE)))
        return;
    st->overpowerUntil = until;
    player->ModifyAuraState(AuraStateType(OVERPOWER_AURA_STATE), true);
    // closes it unless a later dodge has pushed it out since
    player->m_Events.AddEventAtOffset([player, until]()
    {
        CharState* now = sClasslessMgr->FindState(player);
        if (now && now->overpowerUntil == until)
            sClasslessMgr->CloseOverpowerWindow(player);
    }, std::chrono::milliseconds(OVERPOWER_WINDOW_MS));
}

void ClasslessMgr::CloseOverpowerWindow(Player* player)
{
    if (CharState* st = FindState(player))
        st->overpowerUntil = 0;
    if (player->HasAuraState(AuraStateType(OVERPOWER_AURA_STATE)))
        player->ModifyAuraState(AuraStateType(OVERPOWER_AURA_STATE), false);
}

void ClasslessMgr::RemoveAbilityInternal(Player* player, AbilityEntry const& e, bool persist)
{
    CharState& st = GetState(player);
    st.abilities.erase(e.firstSpellId);

    for (uint32 rankSpell : e.ranks)
        if (player->HasSpell(rankSpell))
            player->removeSpell(rankSpell, SPEC_MASK_ALL, false);

    if (persist)
        CharacterDatabase.Execute(
            "DELETE FROM cw_char_abilities WHERE guid = {} AND first_spell = {}",
            player->GetGUID().GetCounter(), e.firstSpellId);

    SyncClassPassives(player);
    DismissOrphanedSummons(player);
    PushCorrectionsUnlessBulk(player);
}

void ClasslessMgr::GrantTalentRankInternal(Player* player, TalentPoolEntry const& t, uint8 newRank, bool persist)
{
    GrantGuard guard(_applyingGrant);
    CharState& st = GetState(player);
    if (!newRank || newRank > t.maxRank)
        return;

    // The rank the Hero actually holds, which is not always newRank - 1: a
    // roll can land on rank 5 outright. Removing rankSpells[newRank - 2]
    // blindly meant a jump from 2 to 5 removed rank 4 -- which was never
    // learned -- and left rank 2's passive applied alongside rank 5's, both
    // modifiers stacking.
    uint8 oldRank = 0;
    if (auto itr = st.talents.find(t.talentId); itr != st.talents.end())
        oldRank = itr->second;
    if (oldRank && oldRank != newRank && t.rankSpells[oldRank - 1]
        && player->HasSpell(t.rankSpells[oldRank - 1]))
        player->removeSpell(t.rankSpells[oldRank - 1], SPEC_MASK_ALL, false);

    player->learnSpell(t.rankSpells[newRank - 1]);
    // Tell the core this is a TALENT, not just a spell. learnSpell applies the
    // passive and the server has always calculated with it, but addTalent is
    // what fills m_talents, and m_talents is all BuildPlayerTalentsInfoData
    // sends. Without it the client never learns the character owns the talent
    // and cannot apply its modifiers to a tooltip -- which is why Thunder Clap
    // kept showing its unmodified rage cost. InitTalentForLevel then recomputes
    // the points (see OnPlayerCalculateTalentsPoints) and sends the packet.
    player->addTalent(t.rankSpells[newRank - 1], player->GetActiveSpecMask(), oldRank);
    player->InitTalentForLevel();
    player->SetFreeTalentPoints(0);
    player->SendTalentsInfoData(false);
    // Recorded before the sync: it ends in StripUnearnedSpells, which takes
    // back any talent spell the Hero's state does not list.
    st.talents[t.talentId] = newRank;
    // a talent that teaches a spell needs its tab now, not at next login
    SyncSpellbookTabs(player);
    // and a talent that teaches the PET a spell has to reach a pet that is
    // already standing there, not wait for the next summon
    CW_SyncTalentPetSpell(player);

    // an ability talent hands over its whole ability line, so the spell keeps
    // ranking up with level instead of stalling at the talent's rank 1
    for (uint32 first : t.abilityLines)
        if (!st.abilities.count(first))
            if (AbilityEntry const* e = GetAbility(first))
                GrantAbilityInternal(player, *e, GrantSource::Talent, persist, false);

    if (persist)
        CharacterDatabase.Execute(
            "REPLACE INTO cw_char_talents (guid, talent_id, talent_rank) VALUES ({}, {}, {})",
            player->GetGUID().GetCounter(), t.talentId, newRank);

    // the rank drives the rarity, so the chat line matches the reveal popup
    Rarity shown = RankRarity(t, newRank);
    if (!_revealSuppress)
        Msg(player, Acore::StringFormat("Talent: {}{}|r rank {}/{} ({}).",
            RarityColor(shown), SpellName(t.rankSpells[newRank - 1]), newRank, uint32(t.maxRank), RarityName(shown)));

    // Whatever this talent cannot be used without: the kit, and the stance or
    // form it is locked to. Safe to run on every rank -- both skip anything
    // already owned, so ranking up hands over nothing twice.
    GrantTalentKit(player, t);
    GrantTalentRequiredForm(player, t);

    // And tell the addon what this talent just changed about the Hero's other
    // spells. The client cannot work a cross-class talent's modifiers out for
    // itself, so the corrected cost, cast time and COOLDOWN are computed
    // server-side and sent as SC records -- and they were only ever sent on
    // login, on /reload, or when the addon asked for the owned-talent list.
    // A talent the Wildcard DEALS goes through none of those: the reveal pops,
    // the talent works, and every tooltip it touches keeps the old number
    // until the next login. Shield Mastery cutting Shield Block's cooldown is
    // exactly that shape -- the cooldown really is shorter, the tooltip says
    // otherwise.
    PushSpellCorrections(player);
}

void ClasslessMgr::RemoveTalentInternal(Player* player, TalentPoolEntry const& t, bool persist)
{
    CharState& st = GetState(player);
    st.talents.erase(t.talentId);

    for (uint8 r = 0; r < t.maxRank; ++r)
    {
        uint32 rankSpell = t.rankSpells[r];
        if (!rankSpell)
            continue;
        // Out of the talent map as well as the spellbook, or the core keeps
        // counting it against m_usedTalentCount and the client keeps drawing
        // its modifier into every tooltip it touches.
        player->_removeTalent(rankSpell, SPEC_MASK_ALL);
        if (!player->HasSpell(rankSpell))
            continue;
        // a rank spell that is also rank 1 of a line the Hero bought or
        // rolled stays: that line owns it now
        if (AbilityEntry const* line = FindAbilityBySpell(rankSpell))
            if (auto o = st.abilities.find(line->firstSpellId);
                o != st.abilities.end() && o->second.source != GrantSource::Talent)
                continue;
        player->removeSpell(rankSpell, SPEC_MASK_ALL, false);
    }

    player->InitTalentForLevel();
    player->SetFreeTalentPoints(0);
    player->SendTalentsInfoData(false);
    CW_SyncTalentPetSpell(player);   // and the pet spell it handed over
    PushSpellCorrections(player);    // the numbers it was moving go back
    SyncClassPassives(player);       // Deep Freeze's immunity state, Chaos Bolt's
    DismissOrphanedSummons(player);  // a Mana Tide Totem it planted

    // the ability line the talent handed over goes with it
    for (uint32 first : t.abilityLines)
        if (auto o = st.abilities.find(first); o != st.abilities.end() && o->second.source == GrantSource::Talent)
            if (AbilityEntry const* e = GetAbility(first))
                RemoveAbilityInternal(player, *e, persist);

    if (persist)
        CharacterDatabase.Execute(
            "DELETE FROM cw_char_talents WHERE guid = {} AND talent_id = {}",
            player->GetGUID().GetCounter(), t.talentId);
}

// Every CLASS spell the Hero has NOT earned, removed.
//
// "Earned" means a rank of an ability they own or a rank spell of a talent they
// own -- so this cannot take away anything bought, rolled, or handed over with
// a form. Everything else is a spell the chassis class gave them for free,
// which is the one thing the classless economy must not allow.
//
// The sweep walks the library AND the spells the core hands out with a class
// skill line, not the library alone. The name dedupe DROPS a duplicate whose
// every rank is class- or quest-taught, which is right for a quest reward but
// leaves a chassis starter with nothing watching it: Seal of Righteousness is
// two spell ids, 20154 and 21084, both auto-learned with the Paladin line, and
// the one the dedupe threw out was never in _abilities to be found. It came
// back free with that line every time the core re-added it, and a Hero who had
// never rolled a paladin ability had it in their spellbook.
//
// _skillLearnedClassSpells is deliberately narrow: only AcquireMethod 1 or 2,
// the same rows learnSkillRewardedSpells teaches, on a class-category line
// with a class mask. 38 spells in the whole game. It holds no proficiency, no
// racial, no riding rank, nothing off a non-class line such as Attack or Duel,
// and no quest reward -- Polymorph: Pig has a SkillLineAbility row but
// AcquireMethod 0, so the mage quest that teaches it keeps working.
uint32 ClasslessMgr::StripUnearnedSpells(Player* player)
{
    CharState& st = GetState(player);

    std::unordered_set<uint32> earned;
    for (auto const& [firstSpell, owned] : st.abilities)
        if (AbilityEntry const* e = GetAbility(firstSpell))
            for (uint32 rank : e->ranks)
                earned.insert(rank);
    for (auto const& [talentId, rank] : st.talents)
        if (TalentPoolEntry const* t = GetTalent(talentId))
            for (uint8 r = 0; r < rank && r < t->rankSpells.size(); ++r)
                if (t->rankSpells[r])
                    earned.insert(t->rankSpells[r]);

    // What came free with something owned is earned too. A kit spell that is
    // not a library line of its own -- Call Pet, Revive Pet, Feed Pet and
    // Dismiss Pet are all kept out of the pool deliberately -- is taught
    // outright by GrantFormKit and recorded nowhere, so without this the next
    // login sweeps it up as unearned and the Hero loses a spell that arrived
    // with Tame Beast, along with wherever it sat on their action bar.
    if (cfg.formKitsEnable)
    {
        for (auto const& [firstSpell, owned] : st.abilities)
            if (AbilityEntry const* e = GetAbility(firstSpell))
                for (uint32 rank : e->ranks)
                    if (auto kit = _formKits.find(rank); kit != _formKits.end())
                        earned.insert(kit->second.begin(), kit->second.end());
        for (auto const& [talentId, rank] : st.talents)
            if (TalentPoolEntry const* t = GetTalent(talentId))
                for (uint8 r = 0; r < t->maxRank && r < t->rankSpells.size(); ++r)
                    if (auto kit = _formKits.find(t->rankSpells[r]); kit != _formKits.end())
                        earned.insert(kit->second.begin(), kit->second.end());
    }

    // So is anything handed over with Runeforging. Two of the recipes -- Rune
    // of Razorice and Rune of Cinderglacier -- carry AcquireMethod 1 on their
    // skill lines, which puts them in _skillLearnedClassSpells and straight
    // into the sweep below. Without this a Hero is given them at 55 and has
    // them taken back on the same login.
    if (cfg.runeforgingEnable)
        for (auto const& grant : cfg.runeforgingGrants)
            earned.insert(grant.first);

    // And what the module teaches everyone. Auto Shot is AcquireMethod 2 on
    // Marksmanship, so it sits in _skillLearnedClassSpells and the sweep below
    // would take it back on the same login that taught it -- which is exactly
    // what should happen when this character turned it off.
    for (uint32 spellId : TaughtSpells(&st, player))
        earned.insert(spellId);

    GrantGuard guard(_applyingGrant);
    uint32 removed = 0;
    auto take = [&](uint32 spellId)
    {
        if (earned.count(spellId) || !player->HasSpell(spellId))
            return;
        // A saved row can sit under a TEMPORARY spell. LoadFromDB loads skills
        // before spells, so the chassis line teaches Holy Light as temporary
        // first and the character_spell row then finds it already known and
        // leaves it that way. removeSpell drops a temporary spell from memory
        // without a database delete, so the row outlived every sweep: gone
        // from the spellbook, back in memory at the next login.
        auto itr = player->GetSpellMap().find(spellId);
        bool const temporary = itr != player->GetSpellMap().end()
            && itr->second->State == PLAYERSPELL_TEMPORARY;
        player->removeSpell(spellId, SPEC_MASK_ALL, false);
        if (temporary)
            CharacterDatabase.Execute("DELETE FROM character_spell WHERE guid = {} AND spell = {}",
                                      player->GetGUID().GetCounter(), spellId);
        ++removed;
    };

    // the library's own lines, including ranks that carry no SkillLineAbility
    // row of their own
    for (auto const& [firstSpell, e] : _abilities)
        for (uint32 rank : e.ranks)
            take(rank);

    // and the free-with-the-line spells, kept by the library or not
    for (uint32 spellId : _skillLearnedClassSpells)
        take(spellId);

    // and talent ranks the Hero never bought. Nothing else takes these back:
    // a character from before the module, or one given talents by command,
    // kept their modifiers with no row in cw_char_talents behind them.
    for (auto const& [talentId, t] : _talents)
        for (uint8 r = 0; r < t.maxRank && r < t.rankSpells.size(); ++r)
            if (uint32 const spellId = t.rankSpells[r]; spellId && !earned.count(spellId) && player->HasSpell(spellId))
            {
                player->_removeTalent(spellId, SPEC_MASK_ALL);
                take(spellId);
            }

    return removed;
}

// Keep the Hero's class skill lines in step with what they know.
//
// This is NOT what draws spellbook tabs -- that turned out to be decided
// entirely on the client, from SkillLineAbility's ClassMask, and is handled by
// the client patch. What this does is stop the chassis class re-teaching its
// starter spells: Player::LoadFromDB re-adds the chassis lines every login and
// fires learnSkillRewardedSpells for each, so a line the Hero has nothing in
// has to come back off, and a line they do have something in is kept so the
// core's own skill bookkeeping (UpdateSkillsForLevel etc.) stays consistent.
//
// Removing is the dangerous direction -- Player::SetSkill unlearns every spell
// attached to a skill line it removes -- so it is only ever done for a line the
// Hero has no EARNED spell in, where by construction there is nothing to lose.
//
// It has to run at every login, not once. Player::LoadFromDB calls
// LearnDefaultSkills on the way in, which re-adds any default skill the
// character is missing -- so the chassis class's line comes back every session
// however cleanly it was removed. Worse, SetSkill then fires
// learnSkillRewardedSpells, and Holy Light and Seal of Righteousness are
// AcquireMethod 2 (LEARNED_ON_SKILL_VALUE) at MinSkillLineRank 1 on line 594, so
// they are re-taught with it. That is the whole reason a Hero kept finding Holy
// Light in a Paladin tab they never trained: stripping the spell alone could
// never hold, because the line that hands it back was still there.
//
// Adding a line has the same property in reverse: SetSkill calls
// learnSkillRewardedSpells, so giving a Hero the Fire line to file a rolled
// Fireball under would also hand them the rest of that line's starter spells
// free. Hence the sweep at the end -- everything unearned goes straight back
// out, whichever direction it arrived from.
void ClasslessMgr::SyncSpellbookTabs(Player* player, bool clearChassisLines)
{
    if (_classSkillLines.empty())
        return;
    CharState& st = GetState(player);
    if (st.exempt)
        return;

    // First, so a passive's own skill line is already in place for the
    // sweeps below. Learning one adds that line, and the line brings its free
    // spells with it, which the strip at the end takes back.
    SyncClassPassives(player);

    // Which lines does the Hero have EARNED spells in? Built from what they
    // own, so it is exactly the set of tabs that would have something in them.
    std::set<uint16> want;
    auto add = [&](uint32 spellId)
    {
        auto itr = _spellSkillLine.find(spellId);
        if (itr != _spellSkillLine.end())
            want.insert(itr->second);
    };
    for (auto const& [firstSpell, owned] : st.abilities)
    {
        // The first spell counts on its own, without resolving the line. An
        // entry can leave the library while a character still owns it -- a
        // config change, an override, a filter -- and dropping its tab would
        // hand every spell on that line to the unlearn cascade in
        // Player::SetSkill, which is how a Hero loses spells they paid for.
        add(firstSpell);
        if (AbilityEntry const* e = GetAbility(firstSpell))
            for (uint32 rank : e->ranks)
                add(rank);
    }
    for (auto const& [talentId, rank] : st.talents)
        if (TalentPoolEntry const* t = GetTalent(talentId))
            for (uint8 r = 0; r < rank && r < t->rankSpells.size(); ++r)
                if (t->rankSpells[r])
                    add(t->rankSpells[r]);

    // What the module TEACHES counts as well as what the Hero earned. These
    // land on real skill lines and SetSkill unlearns everything on a line it
    // removes, so leaving them out of `want` cancelled the grant -- which is
    // exactly what happened to Auto Shot on the Marksmanship line.
    for (uint32 spellId : TaughtSpells(&st, player))
        add(spellId);

    // The Hero line is nobody's class line: no chassis learns it, and a forged
    // spell's SkillLineAbility row says AcquireMethod 0, so nothing but this
    // ever hands the skill out. Without it the client has no tab to file the
    // Hero's spells under and drops them into General. Asked for explicitly,
    // rather than through _spellSkillLine, so it does not depend on the
    // skilllineability_dbc rows having loaded; when they have not, say so.
    if (cfg.forgedEnable)
    {
        bool ownsForged = false;
        for (auto const& [firstSpell, owned] : st.abilities)
            if (AbilityEntry const* e = GetAbility(firstSpell); e && e->forged)
            {
                ownsForged = true;
                break;
            }
        if (ownsForged)
        {
            want.insert(uint16(HERO_SKILL_LINE));
            static bool warned = false;
            if (!warned && !_classSkillLines.count(uint16(HERO_SKILL_LINE)))
            {
                warned = true;
                LOG_WARN("module.classless",
                         "mod-classless-wildcard: skill line {} (Hero) has no SkillLineAbility rows "
                         "loaded: the skilllineability_dbc rows from cw_spells_forged.sql are missing, "
                         "so forged spells will file under General",
                         HERO_SKILL_LINE);
            }
        }
    }

    // What the Hero knows on each line that did NOT come from here: a mount
    // bought from a vendor, a Polymorph learned from a tome, a warlock ritual
    // from a book. SetSkill unlearns every spell on a line it removes, so a
    // line holding one of those has to stay, whatever the library says about
    // it -- `want` is built from what the library GAVE, which is not the same
    // question.
    //
    // Spells that come free WITH the line are deliberately not counted. Those
    // are the chassis's own starter kit, StripUnearnedSpells owns them, and
    // counting them here would keep every chassis line alive forever and
    // defeat the sweep entirely.
    std::set<uint16> keepForOutside;
    for (auto const& [spellId, owned] : player->GetSpellMap())
    {
        if (!owned || owned->State == PLAYERSPELL_REMOVED || !owned->Active)
            continue;
        if (_skillLearnedClassSpells.count(spellId))
            continue;                       // free with the line; not the Hero's doing
        if (FindAbilityBySpell(spellId))
            continue;                       // a library rank: `want` already has it
        auto itr = _spellSkillLine.find(spellId);
        if (itr != _spellSkillLine.end())
            keepForOutside.insert(itr->second);
    }

    GrantGuard guard(_applyingGrant);

    // Line starters held as TEMPORARY over a saved row (see StripUnearnedSpells).
    // Dropping their line below unlearns them the same way removeSpell does,
    // from memory only, so the row is deleted here once the line has gone.
    std::vector<uint32> shadowed;
    for (auto const& [spellId, owned] : player->GetSpellMap())
        if (owned && owned->State == PLAYERSPELL_TEMPORARY && _skillLearnedClassSpells.count(spellId))
            shadowed.push_back(spellId);

    // Drop the chassis class's own skill lines, and any other the Hero has
    // nothing in. This is what removes the lonely "Holy" tab a Paladin chassis
    // starts with, and what stops its auto-learned spells returning.
    //
    // Only ever for lines with nothing earned in them, so the unlearn cascade
    // SetSkill performs has nothing to take.
    //
    // Runeforging is the one exception. It is a class line by category, so it
    // is in _classSkillLines, but a Hero earns nothing on it through the
    // library and it would be swept away every login. Losing it is not a
    // missing tab: Player::SetSkill unlearns every spell on the line it
    // removes, with no class check, so Runeforging and all ten recipes would
    // go with it. GrantRuneforging owns that line.
    if (clearChassisLines)
        for (uint16 line : _classSkillLines)
        {
            if (line == uint16(RUNEFORGING_SKILL_LINE) && player->HasSpell(RUNEFORGING_SPELL))
                continue;
            // Mounts, for exactly the same reason and with a worse blast
            // radius. Every mount a character owns lives on this one line, and
            // they are bought with gold from a vendor rather than earned
            // through the library -- so the Hero "has nothing in it" forever
            // and the sweep would unlearn the lot. The attribution fix above
            // keeps the line out of _classSkillLines on a default realm; this
            // is what holds when IncludeRacials is on and the paladin class
            // mounts put it back.
            if (line == uint16(MOUNTS_SKILL_LINE))
                continue;
            // and anything else the Hero got from outside the module
            if (keepForOutside.count(line))
                continue;
            if (!want.count(line) && player->HasSkill(line))
                player->SetSkill(line, 0, 0, 0);
        }

    for (uint32 spellId : shadowed)
        if (!player->HasSpell(spellId))
            CharacterDatabase.Execute("DELETE FROM character_spell WHERE guid = {} AND spell = {}",
                                      player->GetGUID().GetCounter(), spellId);

    // Then a tab for each school they actually know. The Hero line rides
    // along too: it is in `want` exactly when a forged spell is owned.
    std::set<uint16> give = want;
    if (want.count(uint16(HERO_SKILL_LINE)))
        give.insert(uint16(HERO_SKILL_LINE));
    for (uint16 line : give)
        if (!player->HasSkill(line))
            // value 1 with a level-scaled max, exactly what LearnDefaultSkill
            // gives a class line (SKILL_RANGE_LEVEL) and what UpdateSkillsForLevel
            // re-writes it to on every level-up
            player->SetSkill(line, 0, 1, player->GetMaxSkillValueForLevel());

    // SetSkill fires learnSkillRewardedSpells for every line added, which hands
    // out that line's learned-on-skill starter spells. Take back anything the
    // Hero did not earn, right now rather than at next login -- otherwise a roll
    // that opens a new tab pays out free spells until they relog.
    //
    // Swept whether or not a line was added HERE. Player::addSpell adds a
    // spell's own line for it whenever that line says AcquireMethod 2, so by
    // the time this runs the line can already be present and the free spells
    // already in the book, with nothing for this function to notice.
    StripUnearnedSpells(player);
}

void ClasslessMgr::UpdateAbilityRanks(Player* player)
{
    GrantGuard guard(_applyingGrant);
    CharState& st = GetState(player);
    uint8 level = player->GetLevel();

    for (auto const& [firstSpell, owned] : st.abilities)
    {
        AbilityEntry const* e = GetAbility(firstSpell);
        if (!e)
            continue;

        // The highest rank this level allows, and the highest one held.
        size_t allowed = 0, held = 0;
        bool holdsAny = false;
        for (size_t i = 0; i < e->ranks.size(); ++i)
        {
            if (RankTaught(*e, i, level))
                allowed = i;
            if (player->HasSpell(e->ranks[i]))
            {
                held = i;
                holdsAny = true;
            }
        }

        // Ranks above the level come off. A Rebirth puts a Hero back at
        // level 1 still holding every rank an heirloom reached at the cap,
        // and an heirloom is meant to grow with the new life, not arrive at
        // full strength. removeSpell takes that rank and every one above it.
        // The core deactivated the lower ranks when the higher ones were
        // learned, and does not wake them again, so the top allowed rank is
        // taken off and taught again to put it back in the spellbook; then
        // the client is told to swap every action button from the rank it
        // held to this one. Heirlooms only: nothing else outlives a Rebirth,
        // and a level never drops any other way.
        //
        // Every held rank above is taken off on its own, top first: a line
        // with low ranks is two chains, and a Hero reborn below them holds the
        // stock one, which removing the next low rank would not reach.
        if (owned.source == GrantSource::Heirloom && holdsAny && held > allowed)
        {
            uint32 const was = e->ranks[held];
            uint32 const now = e->ranks[allowed];
            for (size_t i = e->ranks.size(); i-- > allowed + 1;)
                if (player->HasSpell(e->ranks[i]))
                    player->removeSpell(e->ranks[i], SPEC_MASK_ALL, false);
            player->removeSpell(now, SPEC_MASK_ALL, false);
            player->learnSpell(now);
            WorldPacket data(SMSG_SUPERCEDED_SPELL, 4 + 4);
            data << uint32(was);
            data << uint32(now);
            player->SendDirectMessage(&data);
            MoveActionButtons(player, was, now);
        }

        for (size_t i = 0; i < e->ranks.size(); ++i)
            if (RankTaught(*e, i, level) && !player->HasSpell(e->ranks[i]))
                player->learnSpell(e->ranks[i]);
        RetireLowRanks(player, *e);
    }
}

// -------------------------------------------------------------------------
// Classless free-pick operations
// -------------------------------------------------------------------------

bool ClasslessMgr::BuyAbility(Player* player, uint32 firstSpellId, std::string* err)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Classless)
    {
        if (err) *err = st.mode == Mode::Wildcard
            ? "Wildcard Heroes cannot pick abilities. The Wildcard picks for you, and you reroll what you dislike."
            : "Choose your path first (Hero Advancement NPC or .classless mode).";
        return false;
    }
    AbilityEntry const* e = GetAbility(firstSpellId);
    if (!e && sSpellMgr->GetSpellInfo(firstSpellId))
        e = FindAbilityBySpell(sSpellMgr->GetFirstSpellInChain(firstSpellId));

    if (!e || !e->enabled)
    {
        if (err) *err = sSpellMgr->GetSpellInfo(firstSpellId)
            ? Acore::StringFormat("{} is not a Hero ability.", SpellName(firstSpellId))
            : std::string("No Hero ability has that ID.");
        return false;
    }
    if (e->variant && !cfg.elementalInPool)
    {
        if (err) *err = "Elemental variants are not available on this realm.";
        return false;
    }
    if (st.abilities.count(e->firstSpellId))
    {
        if (err) *err = "You already know that ability.";
        return false;
    }
    if (cfg.respectLevelReqs && !e->rankLevels.empty() && e->rankLevels[0] > player->GetLevel())
    {
        if (err) *err = Acore::StringFormat("That ability requires level {}.", uint32(e->rankLevels[0]));
        return false;
    }
    uint32 cost = AbilityCost(*e);
    if (st.abilityEssence < cost)
    {
        if (err) *err = Acore::StringFormat("Not enough Ability Essence ({} needed, {} available).", cost, st.abilityEssence);
        return false;
    }

    st.abilityEssence -= cost;
    GrantAbilityInternal(player, *e, GrantSource::Picked);
    SaveState(player);
    return true;
}

bool ClasslessMgr::UnlearnAbility(Player* player, uint32 firstSpellId, std::string* err)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Classless)
    {
        if (err) *err = "Unlearning is a Classless-path feature. Wildcard Heroes reroll instead.";
        return false;
    }
    AbilityEntry const* e = GetAbility(firstSpellId);
    if (!e && sSpellMgr->GetSpellInfo(firstSpellId))
        e = FindAbilityBySpell(sSpellMgr->GetFirstSpellInChain(firstSpellId));

    if (!e || !st.abilities.count(e->firstSpellId))
    {
        if (err) *err = "You do not own that ability.";
        return false;
    }
    if (st.abilities[e->firstSpellId].source == GrantSource::Talent)
    {
        if (err) *err = "That ability came with a talent and leaves with it. Respec to give it up.";
        return false;
    }
    // A companion cost nothing, so there is nothing to refund and nothing to
    // decide: it goes when the ability that brought it in goes.
    if (st.abilities[e->firstSpellId].source == GrantSource::Companion)
    {
        if (err) *err = "That came free with another ability. Unlearn the one it came with instead.";
        return false;
    }
    // An heirloom cost nothing this life either, and it is the one thing a
    // Rebirth promised would stay.
    if (st.abilities[e->firstSpellId].source == GrantSource::Heirloom)
    {
        if (err) *err = "That is an heirloom carried through Rebirth. It stays with you.";
        return false;
    }

    RemoveAbilityInternal(player, *e);
    if (cfg.refundOnUnlearn)
        st.abilityEssence += AbilityCost(*e);
    PruneCompanions(player);
    SaveState(player);
    Msg(player, Acore::StringFormat("Unlearned {}.", SpellName(e->firstSpellId)));
    return true;
}

bool ClasslessMgr::UnlearnTalent(Player* player, uint32 talentId, std::string* err)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Classless)
    {
        if (err) *err = "Unlearning is a Classless-path feature. Wildcard Heroes reroll instead.";
        return false;
    }
    TalentPoolEntry const* t = GetTalent(talentId);
    auto owned = t ? st.talents.find(talentId) : st.talents.end();
    if (!t || owned == st.talents.end())
    {
        if (err) *err = "You do not own that talent.";
        return false;
    }
    uint8 const ranks = owned->second;
    std::string const name = SpellName(t->rankSpells[0]);
    RemoveTalentInternal(player, *t);
    // what was paid: the first rank only under the flat price, every rank otherwise
    if (cfg.refundOnUnlearn)
        st.talentEssence += cfg.talentFlatCost ? cfg.talentCostPerRank : cfg.talentCostPerRank * ranks;
    // A talent can bring a companion in -- Bestial Wrath brings the pet it
    // needs -- so unlearning it has to let that companion go the same way
    // unlearning an ability does.
    PruneCompanions(player);
    SaveState(player);
    Msg(player, Acore::StringFormat("Unlearned {}.", name));
    return true;
}

bool ClasslessMgr::BuyTalentRank(Player* player, uint32 talentId, std::string* err)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Classless)
    {
        if (err) *err = st.mode == Mode::Wildcard
            ? "Wildcard Heroes cannot pick talents. The Wildcard picks for you."
            : "Choose your path first (Hero Advancement NPC or .classless mode).";
        return false;
    }
    TalentPoolEntry const* t = GetTalent(talentId);
    if (!t || !t->enabled)
    {
        if (err) *err = "Unknown talent.";
        return false;
    }

    uint8 ownedRank = 0;
    if (auto itr = st.talents.find(talentId); itr != st.talents.end())
        ownedRank = itr->second;

    if (ownedRank >= t->maxRank)
    {
        if (err) *err = "That talent is already at max rank.";
        return false;
    }
    // A talent costs one point, not one per rank: only the first rank is
    // charged, so ranking a talent all the way to 5 still costs a single point.
    uint32 cost = (cfg.talentFlatCost && ownedRank > 0) ? 0 : cfg.talentCostPerRank;
    if (st.talentEssence < cost)
    {
        if (err) *err = Acore::StringFormat("Not enough Talent Essence ({} needed, {} available).", cost, st.talentEssence);
        return false;
    }
    // No points-in-tree gate. A class character banks points in one tree and
    // walks down it; a Hero draws from all thirty at once and can never bank
    // them, so the rule can only ever lock deep rows away forever. It was a
    // setting defaulting to off, which meant a realm carrying an older conf
    // kept enforcing it. The tier's LEVEL below is the gate that makes sense
    // and it stays.
    // The tier's own level, the rule the browser labels rows with and the
    // Wildcard roll pool applies: tier R opens at level 10 + 5R. The essence
    // schedule already lands there on its own; this keeps it true whatever
    // the schedule is set to.
    if (cfg.respectLevelReqs && player->GetLevel() < 10 + t->row * 5)
    {
        if (err) *err = Acore::StringFormat("That talent tier requires level {}.", 10 + t->row * 5);
        return false;
    }

    st.talentEssence -= cost;
    GrantTalentRankInternal(player, *t, ownedRank + 1);
    SaveState(player);
    return true;
}

bool ClasslessMgr::Respec(Player* player, std::string* err)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Classless)
    {
        if (err) *err = "Respec is only available on the Classless path (Wildcard Heroes reroll instead).";
        return false;
    }

    // Free, and deliberately so. A Classless Hero can already unlearn every
    // ability and every talent one at a time, each with a full refund, so this
    // reaches a state they could reach for nothing by clicking twenty times.
    // Charging for the fast path would price convenience, not power. Rebirth
    // still costs, because a Wildcard Hero cannot unlearn at all and it is the
    // only way out of a build.
    // An heirloom cost nothing and refunds nothing: it stays.
    std::vector<uint32> ownedAbilities;
    for (auto const& [firstSpell, owned] : st.abilities)
        if (owned.source != GrantSource::Heirloom)
            ownedAbilities.push_back(firstSpell);
    for (uint32 firstSpell : ownedAbilities)
        if (AbilityEntry const* e = GetAbility(firstSpell))
            RemoveAbilityInternal(player, *e);

    std::vector<uint32> ownedTalents;
    for (auto const& [talentId, rank] : st.talents)
        ownedTalents.push_back(talentId);
    for (uint32 talentId : ownedTalents)
        if (TalentPoolEntry const* t = GetTalent(talentId))
            RemoveTalentInternal(player, *t);

    // rebuild full essence pools from the schedule, legacy essence included:
    // a reborn Hero's bonus is part of what they are owed at every level
    uint8 level = player->GetLevel();
    st.abilityEssence = cfg.startingAbilityEssence + LevelsEarned(level, cfg.essenceStartLevel) * cfg.abilityEssencePerLevel
        + st.rebirths * cfg.rebirthLegacyAbilityEssence;
    st.talentEssence = LevelsEarned(level, cfg.talentEssenceStartLevel) * cfg.talentEssencePerLevel
        + st.rebirths * cfg.rebirthLegacyTalentEssence;
    if (st.archetype)
    {
        Msg(player, Acore::StringFormat("You no longer follow |cffffff00{}|r.", ArchetypeName(st)));
        st.archetype = 0;
    }

    SaveState(player);
    Msg(player, Acore::StringFormat("Respec complete. Ability Essence: |cff00ff00{}|r, Talent Essence: |cff00ff00{}|r.",
        st.abilityEssence, st.talentEssence));
    // Everything is gone, so every class line is provably empty: clear
    // them now rather than leave stale empty tabs until the next login.
    SyncSpellbookTabs(player, true);
    return true;
}

// -------------------------------------------------------------------------
// Primary stat allocation ("choose your primary stat allocation,
// and reallocate at will" — free reallocation, like Ascension)
// -------------------------------------------------------------------------

uint32 ClasslessMgr::StatBudget(Player* player) const
{
    if (!cfg.statsEnable)
        return 0;
    return cfg.statStartingPoints + cfg.statPointsPerLevel * (player->GetLevel() - 1);
}

uint32 ClasslessMgr::SpentStatPoints(CharState const& st) const
{
    uint32 total = 0;
    for (uint32 points : st.statAlloc)
        total += points;
    return total;
}

void ClasslessMgr::ApplyStatMods(Player* player)
{
    CharState& st = GetState(player);
    for (uint8 i = 0; i < 5; ++i)
    {
        int32 want = cfg.statsEnable ? int32(st.statAlloc[i] * cfg.statValuePerPoint) : 0;
        if (want == st.appliedStatBonus[i])
            continue;
        if (st.appliedStatBonus[i])
            player->HandleStatFlatModifier(UnitMods(UNIT_MOD_STAT_START + i), TOTAL_VALUE, float(st.appliedStatBonus[i]), false);
        if (want)
            player->HandleStatFlatModifier(UnitMods(UNIT_MOD_STAT_START + i), TOTAL_VALUE, float(want), true);
        st.appliedStatBonus[i] = want;
    }
}

bool ClasslessMgr::SetStatAllocation(Player* player, std::array<uint32, 5> const& alloc, std::string* err)
{
    if (!cfg.statsEnable)
    {
        if (err) *err = "Stat allocation is disabled on this realm.";
        return false;
    }

    uint32 total = 0;
    for (uint32 points : alloc)
        total += points;

    uint32 budget = StatBudget(player);
    if (total > budget)
    {
        if (err) *err = Acore::StringFormat("That allocation needs {} points but you have {}.", total, budget);
        return false;
    }

    CharState& st = GetState(player);
    st.statAlloc = alloc;
    ApplyStatMods(player);
    SaveState(player);

    Msg(player, Acore::StringFormat(
        "Stats allocated. STR +{}, AGI +{}, STA +{}, INT +{}, SPI +{} ({} of {} points).",
        alloc[0] * cfg.statValuePerPoint, alloc[1] * cfg.statValuePerPoint, alloc[2] * cfg.statValuePerPoint,
        alloc[3] * cfg.statValuePerPoint, alloc[4] * cfg.statValuePerPoint, total, budget));
    return true;
}

// -------------------------------------------------------------------------
// Wildcard engine
// -------------------------------------------------------------------------

bool ClasslessMgr::IsBanned(CharState const& st, bool isTalent, uint32 entry) const
{
    for (RollBan const& ban : st.bans)
        if (ban.isTalent == isTalent && ban.entry == entry && ban.rollsLeft > 0)
            return true;
    return false;
}

// A reroll cooldown exists to stop the replacement roll handing back the exact
// thing the Hero just rerolled. It was never meant to outrank keeping a roll at
// the Hero's own level -- but because IsBanned filters the fallback pool too, a
// starved level-legal pool used to mean the Hero got an ability well above
// their level instead. That bites hardest at level 1, where the legal pool is
// smallest and rerolls are free, so players churn them.
//
// So when the legal pool runs dry, the cooldowns are what give way: put them
// all back in play and roll from a healthy pool again. Handing back something
// rerolled a few rolls ago beats handing a level 1 Hero a spell they cannot
// cast for twenty levels.
bool ClasslessMgr::ReleaseCooldowns(CharState& st, ObjectGuid guid, bool isTalent)
{
    std::size_t const before = st.bans.size();
    st.bans.erase(std::remove_if(st.bans.begin(), st.bans.end(),
                                 [isTalent](RollBan const& b) { return b.isTalent == isTalent; }),
                  st.bans.end());
    if (st.bans.size() == before)
        return false;

    SaveBans(guid, st);
    LOG_DEBUG("module.classless",
              "mod-classless-wildcard: {} roll pool starved for guid {}; released {} reroll cooldown(s)",
              isTalent ? "talent" : "ability", guid.GetCounter(), before - st.bans.size());
    return true;
}

void ClasslessMgr::TickBans(CharState& st, ObjectGuid guid)
{
    bool changed = false;
    for (auto itr = st.bans.begin(); itr != st.bans.end();)
    {
        if (--itr->rollsLeft <= 0)
        {
            itr = st.bans.erase(itr);
            changed = true;
        }
        else
            ++itr;
    }
    if (changed)
        SaveBans(guid, st);
}

uint32 ClasslessMgr::OwnedClassMask(CharState const& st) const
{
    // Hero-line abilities carry every class bit so every Hero can draw them;
    // they belong to no class, so they say nothing about which ones you own.
    uint32 mask = 0;
    for (auto const& [firstSpell, owned] : st.abilities)
        if (AbilityEntry const* e = GetAbility(firstSpell))
            if (!e->forged)
                mask |= e->classMask;
    for (auto const& [talentId, rank] : st.talents)
        if (TalentPoolEntry const* t = GetTalent(talentId))
            mask |= t->classMask;
    return mask;
}

// The pick behind an ability roll. Everything RollAbility used to do up to the
// moment it handed the ability over; `exclude` is what the caller holds back.
AbilityEntry const* ClasslessMgr::ChooseAbility(Player* player, CharState& st,
                                                std::vector<uint32> const& exclude, bool& synergy)
{
    ObjectGuid guid = player->GetGUID();
    synergy = false;

    // never deal an ability whose NAME the Hero already owns (duplicate spell
    // ids with identical names exist in the DBC)
    std::unordered_set<std::string> ownedNames;
    for (auto const& [ownedFirst, ownedAb] : st.abilities)
        if (AbilityEntry const* oe = GetAbility(ownedFirst))
            if (!oe->name.empty())
                ownedNames.insert(oe->name);
    // nor one the caller holds back, by id or by name
    for (uint32 id : exclude)
        if (AbilityEntry const* oe = GetAbility(id))
            if (!oe->name.empty())
                ownedNames.insert(oe->name);

    // candidates — tiered: only spells whose rank-1 learn level the Hero has
    // reached (fall back to the full pool if the level-legal one is exhausted)
    std::vector<AbilityEntry const*> candidates;
    std::vector<AbilityEntry const*> anyLevel;
    candidates.reserve(_abilities.size());
    auto buildPool = [&]()
    {
        candidates.clear();
        anyLevel.clear();
        for (auto const& [firstSpell, e] : _abilities)
        {
            if (!e.enabled || st.abilities.count(firstSpell) || IsBanned(st, false, firstSpell))
                continue;
            if (std::find(exclude.begin(), exclude.end(), firstSpell) != exclude.end())
                continue;
            if (e.variant && !cfg.elementalInPool)
                continue;
            if (!e.name.empty() && ownedNames.count(e.name))
                continue;
            anyLevel.push_back(&e);
            if (!cfg.respectLevelReqs || e.rankLevels.empty() || e.rankLevels[0] <= player->GetLevel())
                candidates.push_back(&e);
        }
    };
    buildPool();

    // Every ability the Hero could actually USE is owned or on a reroll
    // cooldown. Release the cooldowns and rebuild rather than reaching above
    // the Hero's level for something they cannot cast -- see ReleaseCooldowns.
    if (candidates.empty() && ReleaseCooldowns(st, guid, false))
        buildPool();

    // Still nothing legal, so the Hero genuinely owns everything at their
    // level. Fall back to the LOWEST-level entries rather than to the whole
    // library: the old "anyLevel" fallback is how a level 1 Hero got dealt
    // Unstable Affliction. A roll is still never lost, it just stays as close
    // to the Hero's level as the remaining pool allows.
    if (candidates.empty() && !anyLevel.empty())
    {
        uint32 best = 0xFFFFFFFF;
        for (AbilityEntry const* e : anyLevel)
            best = std::min<uint32>(best, e->rankLevels.empty() ? 0 : e->rankLevels[0]);
        for (AbilityEntry const* e : anyLevel)
            if ((e->rankLevels.empty() ? 0u : uint32(e->rankLevels[0])) == best)
                candidates.push_back(e);
    }

    if (candidates.empty())
        return nullptr;

    // synergy roll?
    uint32 ownedMask = OwnedClassMask(st);
    if (ownedMask)
    {
        uint32 chance = std::min<uint32>(cfg.wcSynergyBaseChance + st.pity * cfg.wcSynergyIncrement, 100);
        if (roll_chance_i(int32(chance)))
        {
            std::vector<AbilityEntry const*> filtered;
            for (AbilityEntry const* e : candidates)
                if (!e->forged && (e->classMask & ownedMask))
                    filtered.push_back(e);
            if (!filtered.empty())
            {
                candidates = std::move(filtered);
                synergy = true;
            }
        }
    }

    // weighted pick
    uint32 total = 0;
    for (AbilityEntry const* e : candidates)
        total += RollWeight(e->rarity, e->weight);
    AbilityEntry const* chosen = nullptr;
    if (!total) // all weights zero -> uniform pick
        chosen = candidates[urand(0, uint32(candidates.size() - 1))];
    else
    {
        uint32 pick = urand(0, total - 1);
        chosen = candidates.back();
        for (AbilityEntry const* e : candidates)
        {
            uint32 w = RollWeight(e->rarity, e->weight);
            if (pick < w) { chosen = e; break; }
            pick -= w;
        }
    }
    return chosen;
}

uint32 ClasslessMgr::RollAbility(Player* player, GrantSource source)
{
    CharState& st = GetState(player);
    TickBans(st, player->GetGUID());

    bool synergy = false;
    AbilityEntry const* chosen = ChooseAbility(player, st, {}, synergy);
    if (!chosen)
        return 0;

    if (synergy)
    {
        st.pity = 0;
        if (!_revealSuppress)
            Msg(player, Acore::StringFormat("|cff00ff88Synergy roll!|r {} fits the abilities you already own.",
                SpellName(chosen->firstSpellId)));
    }

    // The pool is built to exclude everything owned, so this can only fire if
    // the library changed underneath the roll. Say so rather than re-granting
    // a line, which would stamp over its source and clear its padlock.
    if (st.abilities.count(chosen->firstSpellId))
    {
        LOG_WARN("module.classless", "Roll picked ability {} ({}) which guid {} already owns; skipped",
                 chosen->firstSpellId, SpellName(chosen->firstSpellId), player->GetGUID().GetCounter());
        return 0;
    }

    GrantAbilityInternal(player, *chosen, source);
    SaveState(player);
    // _revealSuppress is on while a whole hand is being dealt at once (the
    // starting hand, a Rebirth): the client shows those in bulk on its own
    // screen, so a die-roll popup per ability is noise. It used to be set in
    // four places and read in none, which left Rebirth firing a popup per
    // ability and the starting hand relying on the addon to throw them away.
    if (!_revealSuppress)
        PushAddon(player, Acore::StringFormat("RV|A|{}|{}|{}",
            chosen->firstSpellId, uint32(chosen->rarity), synergy ? 1 : 0));
    return chosen->firstSpellId;
}

uint8 ClasslessMgr::OwnedClassCount(Player* player) const
{
    if (!player)
        return 0;
    uint32 const mask = OwnedClassMask(const_cast<ClasslessMgr*>(this)->GetState(player));
    uint8 count = 0;
    for (uint8 c = 1; c <= 11; ++c)
        if (mask & (1u << (c - 1)))
            ++count;
    return count;
}

// The pick behind a talent roll, without the grant; see ChooseAbility.
TalentPoolEntry const* ClasslessMgr::ChooseTalent(Player* player, CharState& st,
                                                  std::vector<uint32> const& exclude, bool& synergy)
{
    ObjectGuid guid = player->GetGUID();
    uint32 ownedMask = OwnedClassMask(st);
    synergy = false;

    {
        // tiered: a talent in tree row R unlocks at level 10 + R*5 (the level a
        // vanilla character could first reach that row); fall back to the full
        // pool if the level-legal one is exhausted
        std::vector<TalentPoolEntry const*> candidates;
        std::vector<TalentPoolEntry const*> anyLevel;
        candidates.reserve(_talents.size());
        auto buildPool = [&]()
        {
            candidates.clear();
            anyLevel.clear();
            for (auto const& [talentId, t] : _talents)
            {
                if (!t.enabled || IsBanned(st, true, talentId))
                    continue;
                if (std::find(exclude.begin(), exclude.end(), talentId) != exclude.end())
                    continue;
                // A roll only ever hands over a talent the Hero does not
                // have. Deepening one already held is what a reroll with
                // scrolls is for, so a roll is never spent on something the
                // Hero already owns.
                if (st.talents.count(talentId))
                    continue;
                anyLevel.push_back(&t);
                if (!cfg.respectLevelReqs || player->GetLevel() >= 10 + t.row * 5)
                    candidates.push_back(&t);
            }
        };
        buildPool();

        // same rule as abilities: cooldowns give way before the tier does
        if (candidates.empty() && ReleaseCooldowns(st, guid, true))
            buildPool();

        // when nothing is level-legal even then, drop to the LOWEST tier still
        // available rather than opening up the whole tree
        if (candidates.empty() && !anyLevel.empty())
        {
            uint32 best = 0xFFFFFFFF;
            for (TalentPoolEntry const* t : anyLevel)
                best = std::min<uint32>(best, t->row);
            for (TalentPoolEntry const* t : anyLevel)
                if (t->row == best)
                    candidates.push_back(t);
        }

        if (candidates.empty())
            return nullptr;

        if (ownedMask)
        {
            uint32 chance = std::min<uint32>(cfg.wcSynergyBaseChance + st.pity * cfg.wcSynergyIncrement, 100);
            if (roll_chance_i(int32(chance)))
            {
                std::vector<TalentPoolEntry const*> filtered;
                for (TalentPoolEntry const* t : candidates)
                    if (t->classMask & ownedMask)
                        filtered.push_back(t);
                if (!filtered.empty())
                {
                    candidates = std::move(filtered);
                    synergy = true;
                }
            }
        }

        uint32 total = 0;
        for (TalentPoolEntry const* t : candidates)
            total += RollWeight(t->rarity, t->weight);
        TalentPoolEntry const* chosen = nullptr;
        if (!total) // all weights zero -> uniform pick
            chosen = candidates[urand(0, uint32(candidates.size() - 1))];
        else
        {
            uint32 pick = urand(0, total - 1);
            chosen = candidates.back();
            for (TalentPoolEntry const* t : candidates)
            {
                uint32 w = RollWeight(t->rarity, t->weight);
                if (pick < w) { chosen = t; break; }
                pick -= w;
            }
        }
        return chosen;
    }
}

uint32 ClasslessMgr::RollTalent(Player* player)
{
    CharState& st = GetState(player);
    TickBans(st, player->GetGUID());
    uint32 lastGranted = 0;

    // ONE roll, ONE talent. This used to chain: landing on a talent already
    // owned upgraded it and rolled again, up to four times, and a talent
    // reroll ran the whole thing once per rank refunded. A single reroll of a
    // rank 5 talent could therefore hand over twenty grants.
    {
        bool synergy = false;
        TalentPoolEntry const* chosen = ChooseTalent(player, st, {}, synergy);
        if (!chosen)
            return lastGranted;

        if (synergy)
        {
            st.pity = 0;
            if (!_revealSuppress)
                Msg(player, Acore::StringFormat("|cff00ff88Synergy roll!|r {} fits the abilities you already own.",
                    SpellName(chosen->rankSpells[0])));
        }

        // the roll decides the RANK too, not just the talent, on its own
        // weight ladder: rank 5 is about a tenth as likely as rank 1
        uint8 newRank = RollTalentRank(*chosen, 0);
        if (!newRank)
            return lastGranted; // no rank to give (a zero-rank talent row)
        Rarity shown = RankRarity(*chosen, newRank);

        GrantTalentRankInternal(player, *chosen, newRank);
        lastGranted = chosen->talentId;
        if (!_revealSuppress)
            // field 8 is the talent's maximum rank: the reveal needs it to know
            // whether this one still has a rank left to stake scrolls on
            PushAddon(player, Acore::StringFormat("RV|T|{}|{}|{}|{}|{}|{}",
                chosen->talentId, chosen->rankSpells[newRank - 1], uint32(shown),
                uint32(newRank), synergy ? 1 : 0, uint32(chosen->maxRank)));
    }

    SaveState(player);
    return lastGranted;
}

bool ClasslessMgr::Reroll(Player* player, bool isTalent, uint32 entry, std::string* err,
                          uint32 extraScrolls)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Wildcard)
    {
        if (err) *err = "Rerolls are a Wildcard mechanic.";
        return false;
    }
    if (OnRun(player, ChallengeId::DealtHand))
    {
        if (err) *err = "No rerolls on Dealt Hand. You play what you are dealt.";
        return false;
    }

    bool free = player->GetLevel() < cfg.wcFreeRerollLevel;

    if (isTalent)
    {
        TalentPoolEntry const* t = GetTalent(entry);
        auto itr = st.talents.find(entry);
        if (!t || itr == st.talents.end())
        {
            if (err) *err = "You do not own that talent.";
            return false;
        }

        uint8 const heldRank = itr->second;
        bool const canDeepen = heldRank < t->maxRank;

        // Extra scrolls buy a chance to KEEP this talent and raise its rank
        // rather than trade it away. There is nothing to raise on a maxed one.
        extraScrolls = std::min<uint32>(extraScrolls, cfg.wcTalentUpgradeMaxScrolls);
        if (extraScrolls && !canDeepen)
        {
            if (err) *err = Acore::StringFormat(
                "{} is already at rank {}. There is no higher rank to roll for.",
                SpellName(t->rankSpells[0]), uint32(t->maxRank));
            return false;
        }

        // The reroll itself is one charge, or one scroll when no charge is
        // left, or nothing below the free-reroll level. Every extra is a
        // scroll on top, at any level.
        uint32 scrolls = extraScrolls;
        bool spendCharge = false;
        if (!free)
        {
            if (st.rerolls > 0)
                spendCharge = true;
            else
                ++scrolls;
        }
        if (scrolls && !player->HasItemCount(cfg.wcScrollItemId, int32(scrolls)))
        {
            if (err) *err = extraScrolls
                ? Acore::StringFormat("That costs {} Reroll Scroll{}, and you have {}.", scrolls, scrolls == 1 ? "" : "s",
                      player->GetItemCount(cfg.wcScrollItemId))
                : Acore::StringFormat("No reroll charges or Reroll Scrolls left. You earn {} charges each level, "
                      "or you can buy a Reroll Scroll.", cfg.wcRerollsPerLevel);
            return false;
        }
        if (spendCharge)
            --st.rerolls;
        if (scrolls)
            player->DestroyItemCount(cfg.wcScrollItemId, scrolls, true);

        ++st.pity;

        uint32 const chance = std::min<uint32>(100,
            cfg.wcTalentUpgradeBase + extraScrolls * cfg.wcTalentUpgradePerScroll);
        if (canDeepen && chance && roll_chance_i(int32(chance)))
        {
            // Kept and deepened. Nothing was given up, so nothing is banned.
            uint8 const newRank = RollTalentRank(*t, heldRank);
            if (newRank)
            {
                GrantTalentRankInternal(player, *t, newRank);
                if (!_revealSuppress)
                    PushAddon(player, Acore::StringFormat("RV|T|{}|{}|{}|{}|0|{}",
                        t->talentId, t->rankSpells[newRank - 1],
                        uint32(RankRarity(*t, newRank)), uint32(newRank), uint32(t->maxRank)));
                Msg(player, Acore::StringFormat("{} rises to rank {} of {}.",
                    SpellName(t->rankSpells[0]), uint32(newRank), uint32(t->maxRank)));
                PruneCompanions(player);
                SaveState(player);
                return true;
            }
        }

        // Traded away: it goes, it cannot come straight back, and the Wildcard
        // deals one new talent in its place.
        if (extraScrolls)
            Msg(player, Acore::StringFormat("{} did not hold. The Wildcard deals again.",
                SpellName(t->rankSpells[0])));
        RemoveTalentInternal(player, *t);

        st.bans.push_back({ entry, true, int32(cfg.wcSynergyBanRolls) });
        SaveBans(player->GetGUID(), st);

        RollTalent(player);
    }
    else
    {
        AbilityEntry const* e = GetAbility(entry);
        if (!e && sSpellMgr->GetSpellInfo(entry))
            e = FindAbilityBySpell(sSpellMgr->GetFirstSpellInChain(entry));

        if (!e || !st.abilities.count(e->firstSpellId))
        {
            if (err) *err = "You do not own that ability.";
            return false;
        }
        if (st.abilities[e->firstSpellId].locked)
        {
            // Nothing should ever ask for this: every caller filters locked
            // lines out first. Reaching it means the client's padlock and the
            // server's disagreed, which is worth a line in the log naming both,
            // because the player will report it as a lock that did not hold.
            LOG_WARN("module.classless",
                     "Reroll refused: guid {} asked to reroll LOCKED ability {} ({})",
                     player->GetGUID().GetCounter(), e->firstSpellId, SpellName(e->firstSpellId));
            if (err) *err = "That ability is locked. Unlock it first.";
            return false;
        }
        if (st.abilities[e->firstSpellId].source == GrantSource::Talent)
        {
            if (err) *err = "That ability came with a talent. Reroll the talent instead.";
            return false;
        }
        if (st.abilities[e->firstSpellId].source == GrantSource::Companion)
        {
            if (err) *err = "That came free with another ability. Reroll the one it came with instead.";
            return false;
        }
        if (st.abilities[e->firstSpellId].source == GrantSource::Heirloom)
        {
            if (err) *err = "That is an heirloom carried through Rebirth. It is not rerolled.";
            return false;
        }

        if (!free)
        {
            if (st.rerolls > 0)
                --st.rerolls; // earned charge (granted every level)
            else if (player->HasItemCount(cfg.wcScrollItemId, 1))
                player->DestroyItemCount(cfg.wcScrollItemId, 1, true);
            else
            {
                if (err) *err = Acore::StringFormat("No reroll charges or Reroll Scrolls left. You earn {} charges each level, "
                    "or you can buy a Reroll Scroll.", cfg.wcRerollsPerLevel);
                return false;
            }
        }

        RemoveAbilityInternal(player, *e);

        st.bans.push_back({ e->firstSpellId, false, int32(cfg.wcSynergyBanRolls) });
        SaveBans(player->GetGUID(), st);
        ++st.pity;

        RollAbility(player);
    }

    // Whichever branch ran, the replacement may already need the stance the old
    // entry brought in, so the sweep goes last. A talent reroll matters here
    // too: RemoveTalentInternal takes away the ability lines the talent handed
    // over, and those can have companions of their own.
    PruneCompanions(player);

    SaveState(player);
    return true;
}

uint32 ClasslessMgr::RerollUnlockedAbilities(Player* player, std::string* err)
{
    CharState& st = GetState(player);
    if (st.mode != Mode::Wildcard)
    {
        if (err) *err = "Rerolls are a Wildcard mechanic.";
        return 0;
    }
    if (OnRun(player, ChallengeId::DealtHand))
    {
        if (err) *err = "No rerolls on Dealt Hand. You play what you are dealt.";
        return 0;
    }

    // snapshot from OUR state, not the client's: the ids are guaranteed to be
    // owned right now, and rerolled entries are banned from coming straight
    // back, so nothing in the list can be invalidated by an earlier reroll
    std::vector<uint32> targets;
    uint32 kept = 0;
    for (auto const& [firstSpell, owned] : st.abilities)
    {
        if (owned.source == GrantSource::Talent || owned.source == GrantSource::Companion
            || owned.source == GrantSource::Heirloom)
            continue;
        if (owned.locked)
        {
            ++kept;
            continue;
        }
        targets.push_back(firstSpell);
    }

    // What the server believed the padlocks were, at the moment it acted on
    // them. "It rerolled one I had locked" is otherwise impossible to tell
    // apart from "the lock never reached the server".
    LOG_INFO("module.classless", "Reroll all: guid {} rerolling {} line(s), keeping {} locked",
             player->GetGUID().GetCounter(), uint32(targets.size()), kept);

    uint32 done = 0;
    for (uint32 firstSpell : targets)
    {
        if (!st.abilities.count(firstSpell))
            continue; // defensive: already gone
        std::string one;
        if (!Reroll(player, false, firstSpell, &one))
        {
            // out of charges (or similar): report once, don't spam per ability
            if (err && err->empty())
                *err = one;
            break;
        }
        ++done;
    }
    return done;
}

bool ClasslessMgr::SetLock(Player* player, uint32 firstSpellId, bool locked, std::string* err)
{
    CharState& st = GetState(player);
    AbilityEntry const* e = GetAbility(firstSpellId);
    if (!e && sSpellMgr->GetSpellInfo(firstSpellId))
        e = FindAbilityBySpell(sSpellMgr->GetFirstSpellInChain(firstSpellId));

    if (!e || !st.abilities.count(e->firstSpellId))
    {
        if (err) *err = "You do not own that ability.";
        return false;
    }

    // A lock only protects an ability from a reroll, and neither of these can
    // be rerolled in the first place: they come and go with whatever granted
    // them. Refusing here keeps the chat command in step with the addon and the
    // NPC, which show no padlock on either.
    if (GrantSource const source = st.abilities[e->firstSpellId].source;
        source == GrantSource::Companion || source == GrantSource::Talent || source == GrantSource::Heirloom)
    {
        if (err) *err = source == GrantSource::Companion
            ? "That came free with another ability. It cannot be rerolled, so there is nothing to lock."
            : source == GrantSource::Talent
            ? "That came with a talent. It cannot be rerolled, so there is nothing to lock."
            : "That is an heirloom. It is never rerolled, so there is nothing to lock.";
        return false;
    }

    if (locked && player->GetLevel() >= cfg.wcFreeRerollLevel)
    {
        if (err) *err = Acore::StringFormat(
            "Padlocks only matter while the starting hand is open (below level {}). "
            "From there you reroll one ability at a time, and only the one you pick.",
            uint32(cfg.wcFreeRerollLevel));
        return false;
    }

    OwnedAbility& owned = st.abilities[e->firstSpellId];
    bool const changed = owned.locked != locked;
    owned.locked = locked;
    // Written every time, not only when it changed. An explicit set is the one
    // moment the row can be put right if it ever fell out of step with memory,
    // and re-asking for a lock you already hold is exactly what a player does
    // when the padlock looks wrong.
    CharacterDatabase.Execute(
        "UPDATE cw_char_abilities SET locked = {} WHERE guid = {} AND first_spell = {}",
        owned.locked ? 1 : 0, player->GetGUID().GetCounter(), e->firstSpellId);

    if (changed)
        Msg(player, Acore::StringFormat("{} is now {}.", SpellName(e->firstSpellId),
            owned.locked ? "|cffffff00locked|r" : "unlocked"));
    return true;
}

bool ClasslessMgr::ToggleLock(Player* player, uint32 firstSpellId, std::string* err)
{
    CharState& st = GetState(player);
    AbilityEntry const* e = GetAbility(firstSpellId);
    if (!e && sSpellMgr->GetSpellInfo(firstSpellId))
        e = FindAbilityBySpell(sSpellMgr->GetFirstSpellInChain(firstSpellId));

    bool want = true;
    if (e)
        if (auto o = st.abilities.find(e->firstSpellId); o != st.abilities.end())
            want = !o->second.locked;
    return SetLock(player, firstSpellId, want, err);
}

