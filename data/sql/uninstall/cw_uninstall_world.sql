-- mod-classless-wildcard: WORLD DB uninstall.
-- NOT auto-applied. Run it by hand, with the worldserver STOPPED, only when
-- removing the module. See "Uninstall / revert" in README.md.

-- Class requirements on quests, put back before the backup table is dropped.
-- The module clears quest_template_addon.AllowableClasses so any Hero can take
-- any class's chain; these are the masks it recorded on the way in. Guarded,
-- because the table is absent on an install that never applied the world SQL
-- and a missing-table error here would abort the rest of this script.
DROP PROCEDURE IF EXISTS cw_uninstall_quests;
DELIMITER //
CREATE PROCEDURE cw_uninstall_quests()
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cw_quest_class_backup') THEN
        UPDATE `quest_template_addon` `qta`
          JOIN `cw_quest_class_backup` `b` ON `b`.`ID` = `qta`.`ID`
          SET `qta`.`AllowableClasses` = `b`.`AllowableClasses`;
    END IF;
END//
DELIMITER ;
CALL cw_uninstall_quests();
DROP PROCEDURE IF EXISTS cw_uninstall_quests;

-- Class requirements on items, put back the same way. The module clears
-- item_template.AllowableClass so any Hero can use any class's armour, glyphs,
-- poisons, bags and relics; these are the masks it recorded on the way in.
DROP PROCEDURE IF EXISTS cw_uninstall_item_classes;
DELIMITER //
CREATE PROCEDURE cw_uninstall_item_classes()
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cw_item_class_backup') THEN
        UPDATE `item_template` `it`
          JOIN `cw_item_class_backup` `b` ON `b`.`entry` = `it`.`entry`
          SET `it`.`AllowableClass` = `b`.`AllowableClass`;
    END IF;
END//
DELIMITER ;
CALL cw_uninstall_item_classes();
DROP PROCEDURE IF EXISTS cw_uninstall_item_classes;

-- Class gates on gossip options and achievement criteria
-- (cw_world_class_gossip.sql), put back from the rows it copied.
DROP PROCEDURE IF EXISTS cw_uninstall_class_gossip;
DELIMITER //
CREATE PROCEDURE cw_uninstall_class_gossip()
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cw_conditions_class_backup') THEN
        DELETE FROM `conditions`
          WHERE `SourceTypeOrReferenceId` = 15 AND `SourceGroup` = 4783 AND `SourceEntry` = 1
            AND `ConditionTypeOrReference` = 45;
        INSERT IGNORE INTO `conditions` SELECT * FROM `cw_conditions_class_backup`;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cw_criteria_class_backup') THEN
        UPDATE `achievement_criteria_data` `acd`
          JOIN `cw_criteria_class_backup` `b` ON `b`.`criteria_id` = `acd`.`criteria_id` AND `b`.`type` = `acd`.`type`
          SET `acd`.`value1` = `b`.`value1`;
    END IF;
END//
DELIMITER ;
CALL cw_uninstall_class_gossip();
DROP PROCEDURE IF EXISTS cw_uninstall_class_gossip;

-- module tables
DROP TABLE IF EXISTS `cw_conditions_class_backup`;
DROP TABLE IF EXISTS `cw_criteria_class_backup`;
DROP TABLE IF EXISTS `cw_quest_class_backup`;
DROP TABLE IF EXISTS `cw_item_class_backup`;
DROP TABLE IF EXISTS `cw_form_kits`;
DROP TABLE IF EXISTS `cw_ability_override`;
DROP TABLE IF EXISTS `cw_talent_override`;
DROP TABLE IF EXISTS `cw_archetypes`;

-- module items: scrolls + classless item pack
DELETE FROM `item_template` WHERE `entry` IN (990101, 990102)
   OR (`entry` BETWEEN 990201 AND 990212)   -- classless item pack
   OR (`entry` BETWEEN 990250 AND 990272)   -- Hero heirlooms
   OR (`entry` BETWEEN 990280 AND 990295)   -- classless item pack II
   OR (`entry` BETWEEN 990300 AND 990497)   -- tiered classless gear
   OR (`entry` BETWEEN 991000 AND 991030);  -- Nemesis trophies and charm

-- vendor visibility conditions (older versions gated the tiered gear by level;
-- the shop is split into browsable lists now and installs none of these)
DELETE FROM `conditions` WHERE `SourceTypeOrReferenceId` = 23 AND `SourceGroup` = 990100;

-- The split vendor lists: one packet holds 150 items, so the catalogue is
-- spread over lists 990200+ (990110+ before), each fronted by its own unspawned
-- creature_template clone, and the forged summons sit in 990110+. Remove those
-- with their rows.
DELETE FROM `npc_vendor` WHERE `entry` BETWEEN 990110 AND 990299;
DELETE FROM `creature_template_model` WHERE `CreatureID` BETWEEN 990110 AND 990299;
DELETE FROM `creature_template` WHERE `entry` BETWEEN 990110 AND 990299;

-- Hero Advancement NPC: vendor, template and spawns (schema-adaptive:
-- playerbots forks use creature.id1, stock uses creature.id)
DELETE FROM `npc_vendor` WHERE `entry` = 990100;
DROP PROCEDURE IF EXISTS cw_uninstall_npc;
DELIMITER //
CREATE PROCEDURE cw_uninstall_npc()
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.COLUMNS
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'creature'
                 AND COLUMN_NAME = 'id1') THEN
        DELETE FROM `creature` WHERE `id1` = 990100;
    ELSEIF EXISTS (SELECT 1 FROM information_schema.COLUMNS
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'creature'
                 AND COLUMN_NAME = 'id') THEN
        DELETE FROM `creature` WHERE `id` = 990100;
    END IF;
END//
DELIMITER ;
CALL cw_uninstall_npc();
DROP PROCEDURE IF EXISTS cw_uninstall_npc;
DELETE FROM `creature_template_model` WHERE `CreatureID` = 990100;
DELETE FROM `creature_template` WHERE `entry` = 990100;

-- the chat commands' help text (cw_world_commands.sql)
DELETE FROM `command` WHERE `name` IN ('classless', 'wildcard') OR `name` LIKE 'classless %' OR `name` LIKE 'wildcard %';

-- all-race/class skill validity rows (restores stock race/class skill rules;
-- at next login the core deletes now-invalid cross-class spells and skills
-- from every character automatically)
DELETE FROM `skillraceclassinfo_dbc` WHERE `ID` BETWEEN 990000 AND 990999;

-- playercreateinfo rows added by cw_world_hero_races.sql (and by the older
-- cw_all_race_class.sql, for installs that predate it); no-ops if absent
DELETE FROM `charstartoutfit_dbc` WHERE `ID` >= 900000;

-- the two stock spell scripts this module took over (cw_world_spell_scripts.sql),
-- and the core's own rows put back
DELETE FROM `spell_script_names` WHERE `ScriptName` IN
    ('spell_cw_frenzied_regeneration', 'spell_cw_judgement_of_wisdom',
     'spell_cw_pet_hit_expertise_scaling',
     'spell_cw_dk_blade_barrier', 'spell_cw_dk_death_rune',
     'spell_cw_healing_trance', 'spell_cw_blessing_of_faith',
     'spell_cw_flask_of_the_north', 'spell_cw_t3_6p_bonus',
     'spell_cw_deathbringers_will', 'spell_cw_aura_of_madness',
     'spell_cw_warrior_stance', 'spell_cw_dk_advantage_t10_4p',
     'spell_cw_swear_vendetta', 'spell_cw_improved_barkskin',
     'spell_cw_dk_sudden_doom');
INSERT IGNORE INTO `spell_script_names` (`spell_id`, `ScriptName`) VALUES
(37705, 'spell_item_healing_trance'),
(60510, 'spell_item_soul_preserver'),
(37877, 'spell_pal_blessing_of_faith'),
(67019, 'spell_item_flask_of_the_north'),
(28789, 'spell_pal_t3_6p_bonus'),
(28823, 'spell_sha_t3_6p_bonus'),
(71519, 'spell_item_deathbringers_will_normal'),
(71562, 'spell_item_deathbringers_will_heroic'),
(39446, 'spell_item_aura_of_madness'),
(70656, 'spell_dk_advantage_t10_4p'),
(22842, 'spell_dru_frenzied_regeneration'),
(20186, 'spell_pal_judgement_of_wisdom_mana'),
-- these two were taken over but never put back: without them a realm that
-- uninstalled the module kept the core's scripts bound to nothing
(61013, 'spell_pet_hit_expertise_scalling'),
(61017, 'spell_pet_hit_expertise_scalling'),
(-49018, 'spell_dk_sudden_doom'),
(-49182, 'spell_dk_blade_barrier'),
(-49208, 'spell_dk_death_rune'),
(-49467, 'spell_dk_death_rune'),
(-54639, 'spell_dk_death_rune');

-- module DB-updater bookkeeping, so reinstalling later re-applies cleanly
DELETE FROM `updates` WHERE `name` LIKE 'cw_%';

-- NOT handled here (no safe automatic revert):
--  * the OLD opt-in manual/cw_classless_items.sql overwrote
--    item_template.AllowableClass with -1 for ALL items and kept no backup, so
--    cw_item_class_backup has nothing to restore for those rows. Re-import
--    item_template from the AzerothCore base SQL that matches your core
--    revision. Masks cleared by the current cw_world_item_classes.sql are put
--    back above.
--  * leftover playercreateinfo* INSERTs from older versions are harmless to
--    keep (the client no longer offers those combos); restore from backup if
--    you want them gone.
