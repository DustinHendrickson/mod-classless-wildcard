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

#ifndef MOD_CW_CLASSLESS_MGR_H
#define MOD_CW_CLASSLESS_MGR_H

#include "ClasslessWildcard.h"
#include <functional>
#include <mutex>

class Player;
class Creature;
class Unit;
struct Position;

class ClasslessMgr
{
public:
    static ClasslessMgr* instance();

    ClasslessWildcard::Config cfg;

    void LoadConfig(bool reload);
    void BuildLibrary(); // call once world data (DBC/SpellMgr) is loaded

    // ------- library access -------
    ClasslessWildcard::AbilityEntry const* GetAbility(uint32 firstSpellId) const;
    ClasslessWildcard::TalentPoolEntry const* GetTalent(uint32 talentId) const;
    // How many different classes this Hero has drawn an ability from.
    // Jack of All Trades scales on it, and nothing else can answer it:
    // the class mask lives in the character's state, not on the player.
    uint8 OwnedClassCount(Player* player) const;
    std::map<uint32, ClasslessWildcard::AbilityEntry> const& Abilities() const { return _abilities; }
    std::map<uint32, ClasslessWildcard::TalentPoolEntry> const& Talents() const { return _talents; }
    // resolve any spell id (any rank) to its library entry, nullptr if not in library
    ClasslessWildcard::AbilityEntry const* FindAbilityBySpell(uint32 spellId) const;
    // A forged line by the recipe name cw_forged_spells stores, so a script
    // can name Hurl without knowing where the generator put it. 0 if the
    // line is not registered, which is what a realm with Forged.Enable off
    // looks like.
    uint32 ForgedLine(std::string const& recipe) const;

    // ------- per-character state -------
    ClasslessWildcard::CharState& GetState(Player* player);
    // The same lookup WITHOUT creating an entry, for callers that run every
    // tick: OnPlayerUpdate has nothing to say about a character whose state is
    // not loaded yet, and inserting from there is what put an insert on the
    // hot path in the first place. Returns nullptr when there is none.
    ClasslessWildcard::CharState* FindState(Player* player);
    void UnloadState(ObjectGuid guid);
    // bot/system accounts (e.g. mod-playerbots "rndbot" accounts) play with
    // vanilla class rules so their factories keep working
    bool IsExempt(Player* player) { return GetState(player).exempt; }
    bool IsWildcard(Player* player) { return GetState(player).mode == ClasslessWildcard::Mode::Wildcard; }

    // ------- lifecycle -------
    // Force the character onto the one configured chassis class. Returns true
    // if it actually converted one. Safe to call repeatedly.
    bool EnforceChassis(Player* player);
    void HandleFirstLogin(Player* player);
    void HandleLogin(Player* player);
    void HandleLevelUp(Player* player, uint8 oldLevel);
    bool SetMode(Player* player, ClasslessWildcard::Mode mode, std::string* err = nullptr);

    // ------- classless (free-pick) -------
    bool BuyAbility(Player* player, uint32 firstSpellId, std::string* err);
    bool UnlearnAbility(Player* player, uint32 firstSpellId, std::string* err);
    bool UnlearnTalent(Player* player, uint32 talentId, std::string* err);
    bool BuyTalentRank(Player* player, uint32 talentId, std::string* err);
    bool Respec(Player* player, std::string* err);

    // ------- wildcard -------
    // returns granted entry (firstSpellId / talentId) or 0
    uint32 RollAbility(Player* player, ClasslessWildcard::GrantSource source = ClasslessWildcard::GrantSource::Rolled);
    uint32 RollTalent(Player* player);
    // `extraScrolls` applies to talents only: each one buys a chance to keep
    // the talent and raise its rank instead of trading it away.
    bool Reroll(Player* player, bool isTalent, uint32 entry, std::string* err,
                uint32 extraScrolls = 0);
    // Reroll every unlocked ability in one pass, from the server's own state.
    // The starting hand used to fire one RR per ability from a client snapshot,
    // which went stale the moment the first one landed. Returns how many were
    // rerolled.
    uint32 RerollUnlockedAbilities(Player* player, std::string* err);
    // Set the padlock outright. A lock is the only promise the Wildcard makes
    // about a roll, so the client says which state it wants rather than asking
    // for a flip: a toggle inverts the two ends for good the moment one of them
    // is out of step, and then the padlock on screen is a lie. Idempotent, and
    // it writes the row every time, so an explicit set also repairs a row that
    // fell out of step with memory.
    bool SetLock(Player* player, uint32 firstSpellId, bool locked, std::string* err);
    bool ToggleLock(Player* player, uint32 firstSpellId, std::string* err);
    // Padlocks exist to hold a card back from the starting hand's "reroll
    // everything" pass. Once free rolls are over that pass is gone and every
    // reroll is one ability the player picked, so a leftover lock protects
    // nothing and only refuses what they asked for. Returns how many it freed.
    uint32 ClearStaleLocks(Player* player);

    // ------- displayed resource bar (0 mana, 1 rage, 3 energy, 255 default) -------
    bool SetDisplayPower(Player* player, uint8 powerIdx, std::string* err);
    void ApplyDisplayPower(Player* player); // re-apply saved choice (login)

    // ------- primary stat allocation -------
    uint32 StatBudget(Player* player) const;
    uint32 SpentStatPoints(ClasslessWildcard::CharState const& st) const;
    void   ApplyStatMods(Player* player);   // sync applied bonuses to the allocation
    bool   SetStatAllocation(Player* player, std::array<uint32, 5> const& alloc, std::string* err);

    // ------- onboarding & exits -------
    std::map<uint32, ClasslessWildcard::Archetype> const& Archetypes() const { return _archetypes; }
    // Follow an archetype: it replaces the current build and from then on
    // its abilities and talent ranks are bought for the Hero as each one
    // becomes available. Id 0 stops following.
    bool ApplyArchetype(Player* player, uint32 archetypeId, std::string* err);
    std::string ArchetypeName(uint32 archetypeId) const;
    // the name of what this character follows, its own build included
    std::string ArchetypeName(ClasslessWildcard::CharState const& st) const;
    // A starter archetype by id, or the character's own build for
    // CUSTOM_ARCHETYPE. nullptr when there is neither.
    ClasslessWildcard::Archetype const* FindArchetype(ClasslessWildcard::CharState const& st, uint32 id) const;

    // ------- custom archetypes -------
    // A build the player made, checked here before it is ever followed: every
    // ability and talent must be one they could buy, talents after their
    // prerequisites, and the whole plan must fit the essence a Hero with no
    // Rebirth bonus earns by the cap, so a shared build works for anyone.
    // Cleans the name in place. False with a player-facing reason otherwise.
    bool ValidateCustomArchetype(ClasslessWildcard::Archetype& arch, std::string* err);
    // Every row's problem, for the editor to mark: kind 'A' or 'T', the row's
    // index in its list (0-based) and a code ("gone", "twice", "rank",
    // "never").
    struct RowProblem { char kind = 'A'; uint32 index = 0; char const* code = ""; uint32 extra = 0; };
    std::vector<RowProblem> InspectCustomArchetype(ClasslessWildcard::Archetype const& arch) const;
    // Follow the player's own build, exactly as a starter archetype is
    // followed: the current build is refunded and reset first.
    bool ApplyCustomArchetype(Player* player, ClasslessWildcard::Archetype arch, std::string* err);
    // The character's current build as an ordered plan: bought abilities by
    // unlock level, talents by tier. What "Save my build" starts from.
    ClasslessWildcard::Archetype CurrentBuildAsArchetype(Player* player);
    // What a plan spends against what a Hero with no Rebirth bonus earns by
    // the cap: Ability and Talent Essence, spent and available. An ability
    // that comes free with another entry costs nothing.
    struct PlanBudget { uint32 spentA = 0, totalA = 0, spentT = 0, totalT = 0; };
    PlanBudget BudgetOf(ClasslessWildcard::Archetype const& arch) const;
    std::string SpellNameOf(uint32 spellId) const;   // rank-1 spell name, for chat lines
    struct FollowResult
    {
        uint32 abilities = 0;
        uint32 talentRanks = 0;
        std::vector<std::string> learned;   // ability names bought now
        std::vector<std::string> stalled;   // unlocked, but not affordable
    };
    // Buy the followed archetype's abilities strictly in build order while
    // each is unlocked and affordable, then its talent ranks in order.
    FollowResult FollowArchetype(Player* player);
    // An archetype as following it plays out on this character: every
    // ability and talent with the level it is bought at, simulated from level
    // 1 to the cap with the realm's essence schedule and the character's
    // Rebirth bonus, in the order and by the rules FollowArchetype uses.
    // A level of 0 means the schedule never reaches it.
    // An ability the plan reaches already owned (a form kit, the form an
    // ability needs, a talent's line, an heirloom) costs nothing and is
    // marked free, with the level it arrived at.
    struct PlanStep { uint32 spell = 0; uint8 rarity = 0; uint8 rank = 0; uint8 maxRank = 0; uint8 level = 0; uint32 talentId = 0; bool free = false; };
    struct ArchetypePlan { bool found = false; std::vector<PlanStep> abilities; std::vector<PlanStep> talents; };
    ArchetypePlan PlanArchetype(Player* player, uint32 archetypeId);
    // `heirlooms` are lines the character carries from level 1.
    ArchetypePlan PlanArchetype(ClasslessWildcard::Archetype const& arch, uint32 rebirths,
                                std::vector<uint32> const* heirlooms = nullptr) const;
    // What the build still has to buy, in order, with each unlock level.
    std::vector<std::pair<uint32, uint8>> ArchetypeQueue(Player* player);
    static uint32 LevelsEarned(uint8 level, uint8 startLevel);
    // Rebirth: New Game Plus. Level cap only. Back to level 1 with the build
    // wiped, except the heirlooms named here (owned ability line ids, at most
    // MaxHeirlooms of them), and the quest log and map forgotten unless the
    // player chose keepQuests. Gold, bags,
    // reputation, riding and flight paths stay. The Hero's Rebirth rank goes
    // up by one and pays out from then on: XP rate, stat bonus, legacy
    // essence, one more heirloom next time, a title. The new life is on the
    // path the character already walks: a path is chosen once, for good.
    bool Rebirth(Player* player, std::vector<uint32> const& heirlooms, bool keepQuests, std::string* err);
    uint32 RebirthCost(ClasslessWildcard::CharState const& st) const;  // gold
    uint32 MaxHeirlooms(ClasslessWildcard::CharState const& st) const;
    bool   RebirthEligible(Player* player) const;                      // at the cap
    // Percent added to an XP award for this Hero's rank; kill and dungeon XP
    // on one curve, everything else on a gentler one.
    uint32 RebirthXpPct(Player* player, bool kill) const;
    // The rank's stat percent and titles, applied at login and after a Rebirth.
    void ApplyRebirthMods(Player* player);
    // What heavy armor costs a Hero: one harmful aura per weight worn, scaled
    // by the pieces of it. Cheap; called on the 2-second tick and at login.
    // Tells the addon the amounts in force and at a full set whenever they
    // change, or always with `push` (a state request after a /reload).
    void SyncArmorWeight(Player* player, bool push = false);
    // Send the destroyable totems' item records again (see FreeTotemItems).
    // The client refuses to destroy an item from its own cached copy, which
    // can predate the change. Called at login.
    void SendTotemItems(Player* player) const;
    void SyncRebirthAura(Player* player, uint32 rank);
    uint32 GrantRebirthTitles(Player* player);   // the title granted just now, 0 if none

    // ------- challenge runs -------
    // The list is code (ClasslessMgr.cpp), in id order; the addon is sent it.
    static std::vector<ClasslessWildcard::Challenge> const& Challenges();
    static ClasslessWildcard::Challenge const* GetChallenge(uint8 id);
    // A challenge's text as players read it: the {tokens} in it filled from
    // this realm's config, so the text says what the realm actually does.
    std::string ChallengeText(char const* raw) const;
    static constexpr uint32 HUNTER_ENTRY = 990099;      // Pursued's hunter, cw_world_challenges.sql
    static constexpr uint32 EXTRA_LIFE_SHARDS = 30;
    // A run starts before ModeChoiceDeadline. The character stays on its own
    // path; only the rule and the lives are added.
    bool StartRun(Player* player, uint8 challengeId, std::string* err);
    bool OnRun(Player* player, ClasslessWildcard::ChallengeId id);   // this rule, live, on this character
    // A death on a run. Battleground, arena and duel deaths are free.
    void LoseLife(Player* player, Unit* killer);
    // byRebirth: a Rebirth ended it, not the rule, which changes what the
    // Hero is told (no life was lost, and the Rebirth does not keep level).
    void EndRun(Player* player, bool finished, bool byRebirth = false);
    bool BuyExtraLife(Player* player, std::string* err);
    // Nemesis and the hunter, driven from the rules in ClasslessChallenges.cpp.
    std::string MarkNemesis(Player* player, Creature* killer);
    bool ApplyNemesis(Player* player, Creature* creature);   // on engage; true when it is one
    void NemesisSlain(Player* player, Creature* creature);
    // Every five seconds on a Nemesis run: each nemesis in sight is marked on
    // this Hero's minimap and wears its arrow, for this Hero alone.
    void NemesisTick(Player* player);

    // How a Hero's challenge makes them see and fight one creature: the level,
    // rank and size it has for them. Elite World's elites and a nemesis are
    // this Hero's alone; everyone else sees and fights the creature as it is.
    // The values reach their client through OnPatchValuesUpdate, and their
    // fights with it through the damage hooks (ClasslessChallenges.cpp).
    struct ChallengeView
    {
        uint8 level = 0;
        uint32 rank = 0;
        float scale = 1.0f;
    };
    bool ChallengeViewOf(Player* viewer, Creature const* creature, ChallengeView& out);
    // The run a player is on, kept on the player too. ChallengeViewOf runs for
    // every creature update sent to every player, bots included, and this
    // lets it pass over everyone not on Elite World or Nemesis without taking
    // the state lock. Set wherever CharState::run is.
    static void TagRun(Player* player, uint8 run);
    // Send a creature's level, health, size, model and flags again, so each
    // viewer gets them freshly patched for what they should see.
    static void RefreshChallengeView(Creature* creature);

    // A nemesis is fought as a private copy: a summon of the same creature,
    // visible to its Hero alone (the core's visible-to-summoner-only), made
    // at their level plus the offset with rare elite stats. The original
    // stays for everyone else and is drawn invisible and untargetable for
    // its Hero (OnPatchValuesUpdate), who never fights it.
    void DespawnNemesisCopies(Player* player);
    // Whose copy this is, and of which spawn; empty / 0 when it is none.
    static ObjectGuid NemesisCopyOwner(Creature const* creature, uint32* spawnId = nullptr);
    // Is this the original of one of this Hero's nemeses (hidden from them)?
    bool IsNemesisOriginalOf(Player* viewer, Creature const* creature);
    // `at`: where it appears, when not at its spawn point (a vendetta sworn
    // on it where it stands). It goes home to its spawn point either way.
    // The level its copy fights at: the Hero's plus its offset, never below
    // the creature's own (its template's highest), up to NEMESIS_LEVEL_CAP. A
    // creature far above the Hero is not made easier by killing them.
    uint8 NemesisCopyLevel(Player* player, ClasslessWildcard::NemesisMark const& mark) const;
    Creature* SpawnNemesisCopy(Player* player, uint32 spawnId, ClasslessWildcard::NemesisMark const& mark,
                               Position const* at = nullptr);

    // Swear Vendetta (PLAN-nemesis.md section 2): a stock dummy spell nothing
    // else uses, "Test Whelp Net (Dummy)", named and iconed by the client
    // patch (dbc.SPELL_RENAMES). Taught for a Nemesis run alone.
    static constexpr uint32 SWEAR_VENDETTA_SPELL = 36779;
    void PrepareSwearVendetta();
    bool CanSwearVendetta(Player* player, Creature* target, std::string* err);
    void SwearVendetta(Player* player, Creature* target);

    // Traits. The mark a Hero's copy carries, or null.
    ClasslessWildcard::NemesisMark* MarkOfCopy(Creature const* copy, Player* owner);
    void AddNemesisStrength(ClasslessWildcard::NemesisMark& mark);
    static uint8 RollNemesisWeakness();
    static char const* NemesisStrengthName(uint8 strength);
    static char const* NemesisWeaknessName(uint8 weakness);
    // Its Hero has found something out; true when it is new to them.
    bool LearnNemesis(Player* player, Creature const* copy, uint8 what);
    // A line from the nemesis to its Hero alone (it is visible to no one else).
    void NemesisSay(Player* player, Creature* copy, std::string const& text, bool emote = false);
    bool IsSwornCopy(Creature const* copy, Player* owner);
    // What it says to its Hero, and to no one else: when a fight with it
    // starts, when it kills them again, and when it dies. A creature that
    // talks says it; a beast or an elemental emotes.
    enum class NemesisMoment : uint8 { Engage, Gloat, Death, Sworn };
    void NemesisTaunt(Player* player, Creature* copy, ClasslessWildcard::NemesisMark const& mark, NemesisMoment moment);

    // ---- Vengeance, trophies, the Nemesis Charm (PLAN-nemesis.md section 6) ----
    // A trophy's entry is FIRST + (strength - 1) * 3 + (stars - 1): one per
    // effect and star count. cw_world_nemesis_items.sql.
    static constexpr uint32 NEMESIS_TROPHY_FIRST = 991000;
    static constexpr uint32 NEMESIS_TROPHY_LAST = 991020;
    static constexpr uint32 NEMESIS_CHARM = 991030;
    static constexpr uint8 NEMESIS_CHARM_MAX_RANK = 5;
    static bool IsNemesisTrophy(uint32 entry) { return entry >= NEMESIS_TROPHY_FIRST && entry <= NEMESIS_TROPHY_LAST; }
    static uint8 TrophyStrength(uint32 entry) { return uint8((entry - NEMESIS_TROPHY_FIRST) / 3 + 1); }
    static uint8 TrophyStars(uint32 entry) { return uint8((entry - NEMESIS_TROPHY_FIRST) % 3 + 1); }
    // trophies in the bags (the backpack and the four bags) and the charm,
    // applied as stat changes; run on login and every two seconds
    void ApplyNemesisFx(Player* player);
    void GrantNemesisTrophy(Player* player, uint32 entry);
    // the run's end: on a finish the trophies merge into the charm, either way they go
    void EndNemesisTrophies(Player* player, bool finished);
    // NT: what a star is worth and the charm's ranks, for the addon's tooltips
    void PushNemesisCharm(Player* player);
    void SaveNemesisRun(ObjectGuid guid, ClasslessWildcard::CharState const& st);
    void SaveNemesisCharm(ObjectGuid guid, ClasslessWildcard::CharState const& st);
    // A title for a nemesis, from how it was made and what it is.
    static std::string NemesisTitle(ClasslessWildcard::NemesisMark const& mark);
    // NL: each nemesis, for the tracker's list and the world map pins:
    // NLB, then "NL|name|title|kind|levels|strengths|weakness|zone|x|y" for each, then NLE.
    // What the Hero has not found out yet is sent as "?".
    void PushNemesisList(Player* player);
    void ResyncNemesisCopy(Player* player, Creature* copy, ClasslessWildcard::NemesisMark const& mark,
                           bool made = false);
    // The nemesis mark's arrow and debuff, sent to its Hero alone (the aura
    // itself is passive, so the server never shows it to anyone).
    void SendNemesisMark(Player* player, Creature* creature, bool on);
    // What the server holds and has done for each of this Hero's nemeses, a
    // line each, for .classless nemesis.
    std::vector<std::string> NemesisReport(Player* player);
    void ForgetCreature(ObjectGuid guid);                    // a scaled creature died
    void HunterTick(Player* player, uint32 diffMs);
    void SpawnHunter(Player* player);
    void DespawnHunter(Player* player);
    void HunterSlain(Player* player, Creature* creature);
    // Hourglass: seconds left on this level's clock, 0 off that run. For the
    // addon's run badge.
    uint32 HourglassSecondsLeft(Player* player);
    // The on-screen challenge tracker's live numbers ("RT"): lives, and
    // whatever the run's rule is counting. Sent with every state, on run
    // events, and every 30 seconds while a clock is running.
    void PushRunTracker(Player* player);

    // Buy a Reroll Scroll for gold straight from the addon panel. Cost scales
    // with level. One scroll covers abilities and talents alike -- the split
    // ability/talent scrolls this used to take a selector for are gone.
    bool BuyScroll(Player* player, std::string* err);
    // Gold price of a Reroll Scroll at the given level. Shared by BuyScroll
    // and the addon state packet.
    uint32 ScrollBuyCost(uint8 level) const;

    // ------- helpers -------
    // Strip the shell class's equipped creation gear and equip the neutral Hero
    // outfit. Run at character creation (so the character-select preview is
    // right) and again as part of the first-login starter kit. Returns true
    // when it changed anything -- the creation hook fires AFTER the initial
    // SaveToDB, so the caller must re-save for the change to persist.
    bool ApplyStarterGear(Player* player);
    void TeachProficiencies(Player* player);
    // Settings: stop teaching Auto Shot and take it away, or teach it again.
    bool SetAutoShotOff(Player* player, bool off, std::string* err);
    // A bow, gun or crossbow in the ranged slot: the weapons Auto Shot fires.
    static bool HasAutoShotWeapon(Player const* player);
    // Teach Auto Shot or take it back so it matches the ranged slot and the
    // Settings choice. Runs when the ranged slot changes.
    void SyncAutoShot(Player* player);
    // Riding ranks the Hero has reached the level for. Returns how many were
    // newly taught, so the caller can stay quiet when there is nothing to say.
    uint32 GrantRidingSkill(Player* player);
    uint32 GrantRuneforging(Player* player);
    // Give the Hero the skill lines their spells belong to, so the client files
    // each one under its own spellbook tab instead of dumping them in General.
    // `clearChassisLines` also takes away the class lines the Hero has nothing
    // in. Needed at EVERY login, not once: Player::LoadFromDB re-runs
    // LearnDefaultSkills, which puts the chassis class's lines straight back.
    void SyncSpellbookTabs(Player* player, bool clearChassisLines = false);
    void UpdateAbilityRanks(Player* player); // learn newly available ranks of owned lines
    // Remove class-library spells the Hero did not earn. Runs at every login,
    // not just the first: anything the core re-teaches afterwards would
    // otherwise stay forever.
    uint32 StripUnearnedSpells(Player* player);
    // true while the module itself is teaching spells (lets the learn-spell
    // hook distinguish module grants from trainers/quests)
    bool IsApplyingGrant() const { return _applyingGrant; }
    // Overpower's "only usable after the target dodges", on an aura state of
    // its own instead of the warrior combo point (see GateOverpowerOnDodge).
    // 21 has never been used: no spell in Spell.dbc names it in any of its
    // four aura-state columns, nothing in the core, its scripts or the other
    // modules sets or reads it, SpellInfo::LoadAuraState never maps an aura to
    // it, and SharedDefines.h lists it only as a commented-out "not used". It
    // means this and nothing else.
    static constexpr uint32 OVERPOWER_AURA_STATE = 21;
    // How long a dodge leaves Overpower open: the core's own reactive window.
    static constexpr uint32 OVERPOWER_WINDOW_MS = 5000;
    // A nemesis's mark. 21391 ("Syndicate Tracker (MURP) DND") is a stock
    // spell whose only effect is SPELL_AURA_MOD_STALKED, the tracking half of
    // Hunter's Mark, wearing Hunter's Mark's own visual: the red arrow over
    // the head (SpellVisual 3239, state kit 2950). Nothing in the core, its
    // scripts or the world database casts it. The core sends
    // UNIT_DYNFLAG_TRACK_UNIT only to the caster of such an aura, so the Hero
    // who carries the mark is the one who sees the minimap dot; the arrow is
    // the aura's own and shows to anyone near. The client patch names it
    // Nemesis and gives it a skull (dbc.SPELL_RENAMES, SPELL_ICON_OVERRIDES).
    static constexpr uint32 NEMESIS_TRACK_SPELL = 21391;
    // How long one refresh of the mark lasts: a few rule ticks, so a Hero who
    // walks away or logs out leaves no mark behind. The spell's own duration
    // is permanent.
    static constexpr int32 NEMESIS_MARK_MS = 30000;   // 30 seconds
    // The aura slot the private arrow is sent in. The server hands a unit's
    // visible auras the lowest free slots from 0, so the top of the client's
    // range (MAX_AURAS) is never one a real aura is shown in.
    static constexpr uint8 NEMESIS_MARK_SLOT = 254;
    // Its strengths as buffs and its weakness as a debuff on its frame, sent
    // to its Hero alone like the mark: stock test spells nothing in the game
    // casts, which the client patch names and gives icons (SPELL_RENAMES), and
    // whose tooltips the addon fills with the realm's numbers. Strengths in
    // NemesisStrength order, weaknesses in NemesisWeakness order; the hidden
    // one stands for a weakness not found yet.
    static constexpr uint32 NEMESIS_STRENGTH_SPELLS[7] = { 54060, 70522, 6747, 6748, 15068, 23674, 24653 };
    static constexpr uint32 NEMESIS_WEAKNESS_SPELLS[8] = { 32557, 36676, 45016, 47929, 48031, 48209, 46334, 47464 };
    static constexpr uint32 NEMESIS_HIDDEN_WEAKNESS_SPELL = 33930;
    static constexpr uint8 NEMESIS_WEAKNESS_SLOT = 250;   // and 251 to 253 for its strengths
    void SendNemesisTraits(Player* player, Creature* copy, bool on);
    // A nemesis falling: Corpse Explosion's burst on the body (SpellVisualKit
    // 10828, the impact of 50444) and the level-up glow on the Hero (6375,
    // the cast kit of Level Up 24312).
    static constexpr uint32 NEMESIS_SLAIN_KIT = 10828;
    // Swear Vendetta: Challenging Shout's war cry on the Hero (SpellVisualKit
    // 350), and on the nemesis as it takes the creature's place, Mark of
    // Blood's burst (10648) and Bloodlust's fury (6746)
    static constexpr uint32 VENDETTA_SHOUT_KIT = 350;
    static constexpr uint32 VENDETTA_MARK_KIT = 10648;
    static constexpr uint32 VENDETTA_FURY_KIT = 6746;
    static constexpr uint32 NEMESIS_TRIUMPH_KIT = 6375;
    // Every Overpower in the library: the stock ranks and the elemental
    // variants. Filled when the library is built.
    std::vector<uint32> const& OverpowerSpells() const { return _overpowerSpells; }
    bool OwnsOverpower(Player const* player) const;
    // General talents across classes (cw_talent_reach, see LoadTalentReach):
    // whether a spell modifier from talent spell `talentSpell` (any rank) with
    // operation `op` also reaches `target`, an ability of another class.
    // Read on every spell-modifier check, so a hash lookup and nothing more.
    bool TalentReaches(uint32 talentSpell, uint8 op, uint32 target) const;
    // A dodge opens the window (or holds it open another five seconds); casting
    // Overpower, dying or leaving combat closes it.
    void OpenOverpowerWindow(Player* player);
    void CloseOverpowerWindow(Player* player);
    // A summoned pet outlives the spell that summoned it: losing Summon Imp
    // left the imp standing there for good. Send home anything whose summoning
    // spell the Hero no longer knows. Public because the maintenance tick calls
    // it too: a pet that was temporarily unsummoned (mounted) when its ability
    // went is not standing there to be caught at removal time.
    void DismissOrphanedSummons(Player* player);
    // the core drops action buttons for spells this module teaches a moment
    // too late during login; this puts them back
    void RestoreDroppedActionButtons(Player* player);
    // Tell the client only the spell modifiers it can apply correctly: those
    // from spells of its own class's family. `full` overwrites every bit the
    // core may have sent, for login. See the definition.
    void SyncClientSpellMods(Player* player, bool full);
    // A modifier changed: resync once, a tick later, however many changed.
    void QueueClientSpellModSync(Player* player);
    // true while SyncClientSpellMods is sending, so its own packets pass
    static bool IsSendingClientSpellMods();
    void SaveState(Player* player);          // persist scalar state row
    void AnnounceState(Player* player);      // login summary line
    uint32 AbilityCost(ClasslessWildcard::AbilityEntry const& e) const;
    // A rolled talent can arrive at ANY rank. The rank it lands on decides how
    // rare the find is -- rank 5 is a legendary result -- and since Wildcard
    // rolls cost nothing, a high rank is every one of those ranks for free.
    ClasslessWildcard::Rarity RankRarity(ClasslessWildcard::TalentPoolEntry const& t, uint8 rank) const;
    // Rarity from what an ability DOES, not from when it is learned. See the
    // definition for why each signal is there.
    ClasslessWildcard::Rarity RarityFromPower(uint32 cooldownMs, uint32 talentRow, uint8 level) const;
    // The longest wait on any rank of a line, spell cooldown or category
    // cooldown, whichever the spell actually uses.
    uint32 LineCooldown(ClasslessWildcard::AbilityEntry const& e) const;
    // Weighted pick of a rank above `fromRank`, rarer the higher it goes.
    uint8 RollTalentRank(ClasslessWildcard::TalentPoolEntry const& t, uint8 fromRank) const;
    uint32 RollWeight(ClasslessWildcard::Rarity rarity, uint32 overrideWeight) const;

private:
    ClasslessMgr() = default;

    // `overridden` collects every first_spell that had a row in
    // cw_ability_override, so later passes can leave a realm's own tuning alone.
    void LoadOverrides(std::unordered_set<uint32>* overridden = nullptr);
    // A variant's rarity is its base's, bumped. Variants are built before
    // overrides are read (so a realm can tune a variant row like any other
    // ability), which means every one of them was derived from its base's
    // heuristic rarity rather than its final one. Put that right.
    uint32 ResyncVariants(std::unordered_set<uint32> const& overridden);
    void LoadFormKits();
    // Which library spells need each of the class passives in
    // ClasslessMgr.cpp's CLASS_PASSIVES, read from the spell data.
    void BuildClassPassives();
    // Elemental variants of pool abilities, from cw_ability_variants. They are
    // module-owned spells with no trainer, so they bypass TrainerTaughtOnly
    // and inherit their base's levels, class mask and spellbook tab.
    void LoadVariants();
    // Low ranks below the Death Knight abilities whose numbers are tied to
    // level, from cw_ability_low_ranks (gen_low_ranks.py): a chain of their
    // own, put in front of the line's stock ranks so a Hero learns them from
    // level 10 and is moved onto the stock ranks when those are reached.
    void LoadLowRanks();
    // The other Death Knight abilities, which have no numbers to scale, keep
    // their order but are spread from the Death Knight's levels (heroic start
    // level to the cap) over the low ranks' (their first level to the cap).
    void SpreadDeathKnightLevels();
    // A Death Knight level on that spread; the level itself when the low
    // ranks are not in play. The rune grants are timed by it.
    uint32 DeathKnightLevel(uint32 level) const;
    // The rune spells on the Runeforging line ask for a weapon of level 40 or
    // more (BaseLevel, Spell::CheckItems); a Hero can have Runeforging long
    // before that. The client patch lowers the same column.
    void OpenRuneforging();
    void LoadForgedSpells();
    // Which ability lines each talent's spells head or teach (Pyroblast,
    // Mortal Strike, Mangle); taking the talent grants those lines.
    void ResolveTalentAbilityLines();
    // With a character's state and the character, what that character is
    // taught: the same list less Auto Shot when they turned it off or hold no
    // bow, gun or crossbow. Without them, the realm's list.
    std::vector<uint32> TaughtSpells(ClasslessWildcard::CharState const* st = nullptr,
                                     Player const* player = nullptr) const;
    // Push the addon's tooltip corrections, unless a bulk operation is running
    // and will push once when it finishes.
    void PushCorrectionsUnlessBulk(Player* player);
    // form id -> the library ability that puts you in it, built from spell data
    void BuildFormSpellMap();
    // Give a Hero the stance or form an ability cannot be used without.
    void GrantRequiredForm(Player* player, ClasslessWildcard::AbilityEntry const& e,
                           bool announce = true);
    // The same, for any spell -- which is how a TALENT gets one. Sweeping
    // Strikes needs a warrior stance and Premeditation needs Stealth, and a
    // talent has no ability line to carry the rule for it.
    void GrantRequiredForm(Player* player, uint32 spellId, bool announce = true);
    // The rule both of those and the plan use: the rank spell that puts the
    // caster in the form `spellId` needs, or 0 when it needs none, one the
    // caster already knows does, or no ability grants one (then *noAbility).
    uint32 MissingFormSpell(uint32 spellId, std::function<bool(uint32)> const& knows,
                            bool* noAbility = nullptr) const;
    // The library lines a kit hands over when any of `spells` lands.
    void KitLines(std::vector<uint32> const& spells, std::vector<uint32>& out) const;
    void GrantTalentRequiredForm(Player* player, ClasslessWildcard::TalentPoolEntry const& t,
                                 bool announce = true);
    // Hand over the basic spells that make a freshly gained form or stance
    // usable. Called for every ability grant; does nothing for the vast
    // majority that are not forms.
    void GrantFormKit(Player* player, ClasslessWildcard::AbilityEntry const& form);
    // The same kit, for a talent. A talent is not an ability line, so it needs
    // its own way in: Summon Felguard spends a Soul Shard and Bestial Wrath
    // needs a pet, exactly like the ability lines that carry those.
    void GrantTalentKit(Player* player, ClasslessWildcard::TalentPoolEntry const& t);
    // What both of the above do, once they know which spells just arrived.
    // `ownerSpellId` only names the owner in the message.
    void GrantKit(Player* player, std::vector<uint32> const& ownedSpells, uint32 ownerSpellId);
    // Is this companion still needed -- a form something owned has to be in,
    // or part of the kit of a form still owned? Only abilities the Hero
    // EARNED count, so two companions can never keep each other alive.
    bool IsCompanionJustified(ClasslessWildcard::CharState const& st,
                              ClasslessWildcard::AbilityEntry const& e) const;
    // Take away the free extras nothing needs any more. Returns how many went.
    uint32 PruneCompanions(Player* player);
    // Hand out any stance or form the Hero's earned abilities require but do
    // not have, and re-run the starter kits over everything they own. Runs at
    // login, so a build that predates a form rule -- or a kit pair added to
    // cw_form_kits after the build was made -- is repaired in place.
    void SyncRequiredForms(Player* player);
    // Hold exactly the class passives the Hero's abilities and talents rely
    // on: learn the ones something owned needs, drop the ones nothing does.
    void SyncClassPassives(Player* player);
    // Once a line's stock rank is held, its low ranks go, and the action
    // buttons they sat on point at the stock rank.
    void RetireLowRanks(Player* player, ClasslessWildcard::AbilityEntry const& e);
    // Clear the class tool (totem/relic item) requirement from every library
    // spell. The client patch clears the same two columns and the two must
    // agree, so this is not conditional.
    void StripSpellTools();
    // Let the shaman's elemental totems (Earth, Fire, Water, Air Totem) be
    // destroyed: with the tool requirement gone they only take a bag slot.
    void FreeTotemItems();
    // Take Overpower off combo points: no finishing-move flag, and the
    // OVERPOWER_AURA_STATE as its caster aura state. The client patch makes the
    // same two changes, so this is not conditional.
    void GateOverpowerOnDodge();
    // Check NEMESIS_TRACK_SPELL is still a lone stalked aura, and make it
    // passive so the server never shows it to anyone; its Hero is sent the
    // arrow alone (SendNemesisMark).
    void PrepareNemesisTrack();
    bool _nemesisTrackReady = false;
    // Read cw_talent_reach into _talentReach: every rank of every general
    // talent, by operation, to the abilities of other classes it reaches.
    void LoadTalentReach();
    // The deadline has passed with no path chosen: put the Hero on the realm
    // default and deal a starting hand if that is Wildcard. Returns true if it
    // did anything. Runs at login AND on level-up -- see the comment there.
    bool ApplyDefaultMode(Player* player);
    void LoadCharacter(Player* player, ClasslessWildcard::CharState& st);
    size_t ArchetypeCursor(ClasslessWildcard::CharState const& st, ClasslessWildcard::Archetype const& arch) const;
    // The switch both kinds of archetype share: refund and reset the build,
    // set what is followed, buy what is affordable now, and say so.
    bool SwitchToArchetype(Player* player, uint32 archetypeId, std::string* err);
    void SaveCustomArchetype(Player* player, ClasslessWildcard::Archetype const& arch);
    void GrantAbilityInternal(Player* player, ClasslessWildcard::AbilityEntry const& e,
                              ClasslessWildcard::GrantSource source, bool persist = true,
                              bool announce = true);
    void RemoveAbilityInternal(Player* player, ClasslessWildcard::AbilityEntry const& e, bool persist = true);
    void GrantTalentRankInternal(Player* player, ClasslessWildcard::TalentPoolEntry const& t, uint8 newRank, bool persist = true);
    void RemoveTalentInternal(Player* player, ClasslessWildcard::TalentPoolEntry const& t, bool persist = true);
    void TickBans(ClasslessWildcard::CharState& st, ObjectGuid guid);
    void SaveBans(ObjectGuid guid, ClasslessWildcard::CharState const& st);
    // The pick behind a roll, without the grant: what RollAbility / RollTalent
    // hand over. `exclude` is what the caller holds back from the pick.
    ClasslessWildcard::AbilityEntry const* ChooseAbility(Player* player, ClasslessWildcard::CharState& st,
                                                         std::vector<uint32> const& exclude, bool& synergy);
    ClasslessWildcard::TalentPoolEntry const* ChooseTalent(Player* player, ClasslessWildcard::CharState& st,
                                                           std::vector<uint32> const& exclude, bool& synergy);
    void SaveNemeses(ObjectGuid guid, ClasslessWildcard::CharState const& st);
    void SaveNemesisHeads(ObjectGuid guid, ClasslessWildcard::CharState const& st);
    // Has the live run met what it asks for besides the level cap? Only
    // Nemesis asks for more: its Vengeance.
    bool RunGoalMet(ClasslessWildcard::CharState const& st) const;
    // A run saved with lives on a challenge that has since gone unlimited.
    void CarryRunToUnlimitedLives(ClasslessWildcard::CharState& st);
    void ApplyNemesisTo(Creature* creature, ClasslessWildcard::NemesisMark const& mark);
    // Take this Hero's minimap mark off a nemesis, by spawn id.
    void ClearNemesisTrack(Player* player, uint32 spawnId);
    // Tell the addon which creatures in sight are this Hero's nemeses, so it
    // can give them the elite border. Only sent when the list changes.
    void PushNemesisGuids(Player* player);
    // Nemesis levels already applied to a live creature, by guid: a creature
    // engaged twice is not grown twice, and one that died is forgotten.
    std::unordered_map<ObjectGuid, std::pair<uint8, uint8>> _nemesisApplied;   // levels, deaths
    bool IsBanned(ClasslessWildcard::CharState const& st, bool isTalent, uint32 entry) const;
    // Release every reroll cooldown of one kind. Used when the level-legal pool
    // has been starved by them; returns true if anything was actually freed.
    bool ReleaseCooldowns(ClasslessWildcard::CharState& st, ObjectGuid guid, bool isTalent);
    uint32 OwnedClassMask(ClasslessWildcard::CharState const& st) const;

    void LoadArchetypes();

    std::map<uint32, ClasslessWildcard::AbilityEntry> _abilities;      // firstSpellId -> entry
    std::map<uint32, ClasslessWildcard::TalentPoolEntry> _talents;     // talentId -> entry
    // forged lines by recipe name, for the scripts that reach across lines:
    std::unordered_map<std::string, uint32> _forgedByRecipe;

    // ability talents taken off the Talents list, their line standing in:
    // kept aside for prerequisite checks, tree point counts and migration
    std::map<uint32, ClasslessWildcard::TalentPoolEntry> _replacedTalents;
    std::map<uint32, ClasslessWildcard::Archetype> _archetypes;
    std::unordered_map<uint32, uint32> _spellToFirst;                  // any rank -> firstSpellId
    // every spell of the low chains in cw_ability_low_ranks, which the
    // SkillLineAbility pass leaves to LoadLowRanks
    std::unordered_set<uint32> _lowRankSpells;
    // the spread SpreadDeathKnightLevels applied: Death Knight levels from
    // _dkSpreadFrom to _dkSpreadCap over _dkSpreadTo to the cap (0: none)
    uint32 _dkSpreadFrom = 0;
    uint32 _dkSpreadTo = 0;
    uint32 _dkSpreadCap = 0;
    // form/stance spell (any rank) -> the basic spells that come with it
    std::unordered_map<uint32, std::vector<uint32>> _formKits;
    // the totem items FreeTotemItems made destroyable, re-sent at login
    std::vector<uint32> _freedTotemItems;
    // class passive -> every ability rank and talent rank spell that needs it
    std::unordered_map<uint32, std::unordered_set<uint32>> _classPassiveOwners;
    // shapeshift form id -> the RANK spell that grants that form. Not the
    // first rank: Dire Bear Form is rank 2 of Bear Form and grants a
    // different form id, so the line alone cannot answer which is which.
    std::unordered_map<uint32, uint32> _formSpells;
    // form -> the TALENT that grants it. Moonkin Form, Tree of Life,
    // Metamorphosis and Shadowform are talents, not abilities, so they are not
    // in _formSpells and the form kit cannot hand them over: a 31-point talent
    // is not something to give away with a 2-essence ability. Kept so the Hero
    // can at least be told where the form comes from instead of being handed a
    // spell that does nothing.
    std::unordered_map<uint32, uint32> _formTalents;
    // spell (any rank) -> the class skill line it is filed under, and the set of
    // every class skill line the library touches
    std::unordered_map<uint32, uint16> _spellSkillLine;
    // Class spells the core hands out WITH their skill line, which is what
    // Player::learnSkillRewardedSpells teaches whenever a line is added.
    // The strip needs these by id whether or not the library kept them.
    std::unordered_set<uint32> _skillLearnedClassSpells;
    std::set<uint16> _classSkillLines;
    // Guards _states ONLY -- the container, not the CharStates in it.
    //
    // Maps update on their own threads, so two of them insert into this at the
    // same moment whenever two players on different maps are seen for the
    // first time. An unordered_map insert can rehash, which relinks every
    // bucket while the other thread is walking them, and the result was a
    // crash inside _Try_emplace reached from Map::Update.
    //
    // The CharStates themselves need no lock: a player is on one map and that
    // map runs on one thread, so nobody else touches their entry. Rehashing
    // does not invalidate references to elements either, so a CharState& a
    // caller is holding stays good while another thread inserts.
    std::mutex _statesLock;
    std::unordered_map<ObjectGuid::LowType, ClasslessWildcard::CharState> _states;
    bool _libraryBuilt = false;
    bool _applyingGrant = false;
    std::vector<uint32> _overpowerSpells;   // see OverpowerSpells()
    // talent rank spell -> spell-modifier operation -> abilities it also
    // reaches. Built once at startup, read-only after, so no lock.
    std::unordered_map<uint32, std::unordered_map<uint8, std::unordered_set<uint32>>> _talentReach;
    // true while handing out a form's starter kit, so a kit spell that is
    // itself a form cannot start the whole thing over
    bool _grantingKit = false;
    // true while batch-granting (starting hand, rebirth replay): the client
    // shows those results in bulk, so per-roll reveal popups are suppressed
    bool _revealSuppress = false;

    // Saves and restores rather than clearing: granting a form now grants its
    // starter kit too, so these nest. Clearing on the inner scope's exit would
    // drop _applyingGrant while the outer grant is still running, and the
    // learn-spell hook would take the rest of it for an outside source and
    // revert it.
    // Set while something is changing a build in bulk -- a level-up, an
    // archetype follow, a starting hand. Individual grants skip their own
    // correction push and the bulk operation sends one at the end.
    bool _bulkCorrections = false;

    struct GrantGuard
    {
        explicit GrantGuard(bool& flag) : _flag(flag), _prev(flag) { _flag = true; }
        ~GrantGuard() { _flag = _prev; }
        bool& _flag;
        bool  _prev;
    };
};

// ClasslessForgedScripts.cpp. Medicinal Venom teaches the Venom Beetle its
// heal, and the only place that happened was Pet::AddToWorld -- so buying the
// talent with the beetle already out did nothing until the next summon, and
// the talent's own text ("Your Venom Beetle learns Healing Spit") was a lie
// until then. Called wherever a talent rank is granted or taken away.
void CW_SyncTalentPetSpell(Player* player);

#define sClasslessMgr ClasslessMgr::instance()

#endif
