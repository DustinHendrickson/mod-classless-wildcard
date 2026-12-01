#!/usr/bin/env python3
"""Low ranks for the Death Knight abilities, so a Hero can learn them before 55.

Every Death Knight ability starts at level 55 or later, with level-55 numbers,
because a Death Knight starts there. A Hero levels from 1, and handing a
level-10 Hero the level-55 rank of Icy Touch would be handing them an endgame
spell. So the nine lines whose numbers are tied to level get nine ranks of
their own below the stock ones, at levels 10, 15 ... 50, each the stock rank 1
with its level-tied values brought down to that level. The elemental copies of
the four Death Knight strikes get the same nine, built by the elemental
generator's own build_variant from these rows, so a Fiery Plague Strike at 20
is a level-20 Plague Strike dealt as Fire.

The new ranks are a CHAIN OF THEIR OWN, not ranks 1-9 in front of the stock
ones. Four of the nine lines carry a core script bound to the whole stock chain
by its first rank (spell_script_names -47541 Death Coil, -49998 Death Strike,
-48721 Blood Boil, -43265 Death and Decay), and the core refuses a negative id
that is not a first rank, so moving the first rank would take those scripts
from every Death Knight on the realm. Each low chain gets its own copy of the
binding and of the spell-power rows (spell_bonus_data) the stock ranks have.
The module learns the low ranks below 55 and swaps a Hero onto the stock rank
when it is reached (ClasslessMgr::RetireLowRanks), action buttons included.

What counts as level-tied, per line, is in LINES below: a flat weapon bonus, a
spell's damage, Death Coil's dummy value (spell_dk_death_coil deals it), Death
and Decay's per-second damage, Horn of Winter's Strength and Agility. Weapon
percentages, per-disease bonuses and Death Strike's heal (a share of maximum
health) are not, and are copied as they are. Damage is priced off the forged
spells' curve (gen_forged_spells.CURVE, the median of every trainable class
rank at each level) as a ratio to the stock rank's own level; Horn of Winter
off Strength of Earth, the game's own Strength and Agility buff, which it
matches exactly at 65.

All of it is behind ClasslessWildcard.DeathKnight.EarlyLevels, off by default:
the rows ship either way, and nothing teaches them while it is off. So the
client patch leaves the stock ranks' text alone. The ranks read Rank 1 to Rank
9, and on a realm with the option on the addon numbers the stock ones after
them, Rank 10 and up (the server's LR message tells it which).

Runeforging rides along. Its rune spells refuse a weapon below level 40
(Spell.dbc BaseLevel 40, Spell::CheckItems), which a Hero who has Runeforging
early would always hit. The manifest lowers it to 1 for every rune spell on
the Runeforging line; the server does the same in memory
(ClasslessMgr::OpenRuneforging), both read from the same data.

Writes, from one source:
    ../db-world/cw_spells_low_ranks.sql          spell_dbc, skilllineability_dbc,
                                                 spell_ranks, spell_script_names,
                                                 spell_bonus_data, cw_ability_low_ranks
    ../../../client-patch/low_ranks_manifest.json
                                                 the rows the installer appends
                                                 and the level edits

Run:  python3 gen_low_ranks.py [--dbc DIR] [--core DIR]
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from gen_elemental_variants import (Dbc, F, SPELL_DBC_COLUMNS, LOCALE_BLOCKS,  # noqa: E402
                                    FLOAT_FIELDS, ELEMENT_BY_KEY, spell_values,
                                    sql_literal, build_variant, candidates)
from gen_forged_spells import anchor  # noqa: E402

OUT_SQL = os.path.join(HERE, os.pardir, "db-world", "cw_spells_low_ranks.sql")
OUT_MANIFEST = os.path.join(HERE, os.pardir, os.pardir, os.pardir,
                            "client-patch", "low_ranks_manifest.json")
ELEMENTAL_MANIFEST = os.path.join(HERE, os.pardir, os.pardir, os.pardir,
                                  "client-patch", "elemental_manifest.json")
DEFAULT_DBC = r"B:\New folder\dbc"
DEFAULT_CORE = os.path.normpath(os.path.join(HERE, *[os.pardir] * 5))

# ---- what is made -------------------------------------------------------------
LEVELS = list(range(10, 51, 5))          # nine ranks, 10 to 50

# (stock rank 1, the effect slots whose value is tied to level, how to price them)
# Slot numbers are 0-based. Everything not listed is copied as it is.
LINES = [
    dict(first=45462, slots=(0,), curve="dmg"),   # Plague Strike: weapon damage plus a flat bonus
    dict(first=45902, slots=(0,), curve="dmg"),   # Blood Strike: the same; slot 2 is per disease
    dict(first=45477, slots=(0,), curve="dmg"),   # Icy Touch: Frost damage
    dict(first=47541, slots=(0,), curve="dmg"),   # Death Coil: the dummy value is the damage
    dict(first=49998, slots=(0,), curve="dmg"),   # Death Strike: flat bonus; the heal is % of health
    dict(first=49020, slots=(0,), curve="dmg"),   # Obliterate: flat bonus; slot 2 is per disease
    dict(first=48721, slots=(0,), curve="dmg"),   # Blood Boil: Shadow damage
    dict(first=43265, slots=(0,), curve="dmg"),   # Death and Decay: damage every second
    dict(first=57330, slots=(0, 1), curve="stat"),  # Horn of Winter: Strength and Agility
]

# ---- id blocks ----------------------------------------------------------------
# Line i, sub-block j (0 the line itself, 1-7 its elemental copies by element
# index), rank k: BASE + (i * 8 + j) * 16 + k. Clear of the elemental block
# (950000-957167) and the forged one (960000-962047); validate_id_ranges.py
# checks no other file writes inside it.
SPELL_BASE = 958000
SLA_BASE = 31000                          # elemental 22000-29167, forged from 35000
PER_LINE = 8 * 16
SPELL_BLOCK_END = SPELL_BASE + len(LINES) * PER_LINE - 1
SLA_BLOCK_END = SLA_BASE + len(LINES) * PER_LINE - 1

# Horn of Winter's core fix (SpellInfoCorrections.cpp, "stacking issues"),
# applied there to 57330 and 57623 by id, so it is baked into its low ranks.
HORN_OF_WINTER = 57330
SPELL_ATTR2_IGNORE_LINE_OF_SIGHT = 0x00000004

SKILL_RUNEFORGING = 776
E_ENCHANT_ITEM = 53
STAT_BUFF_NAME = "Strength of Earth"       # the shaman's own; aura 29 on both stats
A_MOD_STAT = 29
# the totem's party aura; 31634, an NPC copy at 20 for level 10, uses 128
E_AREA_AURA_PARTY = 65


def scaled(value, factor):
    return max(1, int(round(value * factor)))


def stat_curve(spell):
    """Strength of Earth's (level, value) points, from its own rows."""
    pts = {}
    for r in range(spell.rows):
        if spell.s(r, F["SpellName"]) != STAT_BUFF_NAME:
            continue
        level = spell.u(r, F["SpellLevel"])
        for e in range(3):
            if spell.u(r, F["Effect"] + e) == E_AREA_AURA_PARTY \
                    and spell.u(r, F["EffectApplyAuraName"] + e) == A_MOD_STAT and level:
                pts[level] = spell.i(r, F["EffectBasePoints"] + e) + 1
                break
    if len(pts) < 2:
        sys.exit("no %s ranks found to price Horn of Winter" % STAT_BUFF_NAME)
    return sorted(pts.items())


def interpolate(pts, level):
    if level <= pts[0][0]:
        return float(pts[0][1])
    for (l0, v0), (l1, v1) in zip(pts, pts[1:]):
        if l0 <= level <= l1:
            return v0 + (v1 - v0) * (level - l0) / float(l1 - l0)
    return float(pts[-1][1])


# ---- the core's own data about the stock chains --------------------------------

def sql_tuples(path, table):
    """Top-level tuples of every INSERT INTO `table` in a mysqldump, split at
    top-level commas with quotes respected (a naive regex drops rows whose
    strings hold parentheses)."""
    text = io.open(path, encoding="utf-8", errors="replace").read()
    out = []
    for m in re.finditer(r"INSERT INTO `%s` VALUES\s*" % table, text):
        i, depth, quoted, buf, row = m.end(), 0, False, [], []
        while i < len(text):
            c = text[i]
            if quoted:
                if c == "\\":
                    buf.append(text[i:i + 2]); i += 2; continue
                if c == "'":
                    quoted = False
                buf.append(c)
            elif c == "'":
                quoted = True; buf.append(c)
            elif c == "(":
                depth += 1
                if depth > 1:
                    buf.append(c)
            elif c == ")":
                depth -= 1
                if depth == 0:
                    row.append("".join(buf).strip()); out.append(row); buf, row = [], []
                else:
                    buf.append(c)
            elif c == "," and depth == 1:
                row.append("".join(buf).strip()); buf = []
            elif c == ";" and depth == 0:
                break
            elif depth >= 1:
                buf.append(c)
            i += 1
    return out


def stock_chains(core):
    """first rank -> [rank ids in rank order], from the core's spell_ranks."""
    chains = {}
    for first, sp, rank in sql_tuples(os.path.join(core, "spell_ranks.sql"), "spell_ranks"):
        chains.setdefault(int(first), []).append((int(rank), int(sp)))
    return {f: [sp for _r, sp in sorted(v)] for f, v in chains.items()}


def stock_scripts(core):
    """spell id (negative for a whole chain) -> [script names]."""
    out = {}
    for sid, name in sql_tuples(os.path.join(core, "spell_script_names.sql"), "spell_script_names"):
        out.setdefault(int(sid), []).append(name.strip("'"))
    return out


def stock_bonus(core):
    """spell id -> (direct, dot, ap, ap_dot, comment)."""
    out = {}
    for row in sql_tuples(os.path.join(core, "spell_bonus_data.sql"), "spell_bonus_data"):
        out[int(row[0])] = (float(row[1]), float(row[2]), float(row[3]), float(row[4]),
                            row[5].strip("'") if len(row) > 5 else "")
    return out


# ---- rows ----------------------------------------------------------------------

def sla_row(sla, spell_id):
    """The spell's SkillLineAbility row, a class-masked one first: Death Knight
    rows often leave the mask empty (Horn of Winter's does), the line itself
    being the Death Knight's."""
    rows = [r for r in range(sla.rows) if sla.u(r, 2) == spell_id]
    rows.sort(key=lambda r: not sla.u(r, 4))
    return [sla.u(rows[0], k) for k in range(14)] if rows else None


def low_base_rows(spell, sla, line, line_index, stat_pts):
    """The line's nine low ranks, as full rows with their SkillLineAbility row."""
    first = line["first"]
    row = spell.row_of(first)
    stock = spell_values(spell, row)
    stock_level = stock[F["SpellLevel"]] or stock[F["BaseLevel"]]
    stock_sla = sla_row(sla, first)
    if stock_sla is None:
        sys.exit("%d has no class SkillLineAbility row" % first)
    block = SPELL_BASE + line_index * PER_LINE
    out = []
    for k, level in enumerate(LEVELS):
        vals = list(stock)
        vals[F["Id"]] = block + k
        vals[F["SpellLevel"]] = level
        vals[F["BaseLevel"]] = level
        for e in line["slots"]:
            bp = vals[F["EffectBasePoints"] + e] + 1
            die = vals[F["EffectDieSides"] + e]
            if line["curve"] == "stat":
                factor = interpolate(stat_pts, level) / float(bp)
            else:
                factor = anchor("dmg", level) / anchor("dmg", stock_level)
            vals[F["EffectBasePoints"] + e] = scaled(bp, factor) - 1
            if die > 1:
                vals[F["EffectDieSides"] + e] = scaled(die, factor)
        if first == HORN_OF_WINTER:
            vals[F["EffectImplicitTargetA"] + 1] = 0
            vals[6] |= SPELL_ATTR2_IGNORE_LINE_OF_SIGHT          # AttributesEx2
        vals[F["Rank"]] = "Rank %d" % (k + 1)
        s = list(stock_sla)
        s[0] = SLA_BASE + line_index * PER_LINE + k
        s[2] = block + k
        # AcquireMethod 0: the stock rank 1 of Plague Strike, Icy Touch, Blood
        # Strike and Death Coil says 1/2 (learned with the class), which copied
        # here would make the core hand the low ranks out with the skill line
        s[9] = 0
        # the spellbook hides a rank once the one named here is known; the top
        # low rank gives way to the stock rank 1
        s[8] = block + k + 1 if k + 1 < len(LEVELS) else first
        out.append(dict(id=block + k, first=block, line=first, base=first, level=level,
                        rank=k + 1, values=vals, sla=s))
    return out


class Overlay:
    """Spell.dbc with extra rows, so build_variant can read a low rank as its
    base the way it reads a stock one."""

    def __init__(self, spell, extra):
        self.spell = spell
        self.extra = extra

    def row_of(self, ident):
        return ("x", ident) if ident in self.extra else self.spell.row_of(ident)

    def _get(self, row, field, fn):
        if isinstance(row, tuple):
            return self.extra[row[1]][field]
        return fn(row, field)

    def u(self, row, field):
        return self._get(row, field, self.spell.u)

    def i(self, row, field):
        return self._get(row, field, self.spell.i)

    def f(self, row, field):
        return self._get(row, field, self.spell.f)

    def s(self, row, field):
        return self._get(row, field, self.spell.s)


def apply_fields(values, fields):
    out = list(values)
    for key, value in fields.items():
        out[int(key)] = value
    return out


# ---- main ----------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dbc", default=DEFAULT_DBC)
    ap.add_argument("--core", default=DEFAULT_CORE, help="AzerothCore checkout")
    ap.add_argument("--out-sql", default=OUT_SQL)
    ap.add_argument("--out-manifest", default=OUT_MANIFEST)
    args = ap.parse_args(argv)

    def dbc(name):
        return Dbc(os.path.join(args.dbc, name))

    spell, sla, skill, talent = dbc("Spell.dbc"), dbc("SkillLineAbility.dbc"), dbc("SkillLine.dbc"), dbc("Talent.dbc")
    icon, visual, span = dbc("SpellIcon.dbc"), dbc("SpellVisual.dbc"), dbc("SpellDuration.dbc")
    durations = {ident: span.i(row, 1) for ident, row in span.index.items()}
    core = os.path.join(args.core, "data", "sql", "base", "db_world")
    chains, scripts, bonus = stock_chains(core), stock_scripts(core), stock_bonus(core)
    stat_pts = stat_curve(spell)
    elemental = json.load(io.open(ELEMENTAL_MANIFEST, encoding="utf-8"))
    run = dict(kv.split("=") for kv in elemental["run"].split())
    coeff_pct, sp_coeff = int(run["coefficient"]), float(run["spellpower"])
    _groups, ordered, _pool = candidates(spell, sla, skill, talent)

    # the elemental lines, by (stock first rank, element), with every rank
    variant_lines = {}
    for v in elemental["variants"]:
        variant_lines.setdefault(v["first"], []).append(v)
    by_base = {}
    for first, ranks in variant_lines.items():
        ranks.sort(key=lambda v: v["rank"])
        by_base[(ranks[0]["base"], ranks[0]["element"])] = ranks

    spells, lines = [], []
    for i, line in enumerate(LINES):
        first = line["first"]
        stock_chain = chains.get(first)
        if not stock_chain or stock_chain[0] != first:
            sys.exit("%d is not the first rank of a chain in spell_ranks" % first)
        low = low_base_rows(spell, sla, line, i, stat_pts)
        stock = spell_values(spell, spell.row_of(first))
        for r in low:
            r.update(name=stock[F["SpellName"]], rank_text=r["values"][F["Rank"]],
                     description=stock[F["Description"]], tooltip=stock[F["ToolTip"]],
                     client_base=first,
                     fields={k: v for k, v in enumerate(r["values"])
                             if k not in range(136, 204) and v != stock[k]})
        spells.extend(low)
        lines.append((first, low[0]["id"]))

        # the elemental copies of this line, rebuilt from each low rank
        base_name = stock[F["SpellName"]]
        overlay = Overlay(spell, {r["id"]: r["values"] for r in low})
        for (base_first, element), stock_ranks in sorted(by_base.items()):
            if base_first != first:
                continue
            elem = ELEMENT_BY_KEY[element]
            r1 = stock_ranks[0]
            r1_values = apply_fields(stock, r1["fields"])
            block = SPELL_BASE + i * PER_LINE + elem["idx"] * 16
            built = []
            for k, r in enumerate(low):
                v, why = build_variant(overlay, sla, icon, visual, durations, r["id"],
                                       ordered.index(base_name), k, elem, block, coeff_pct, sp_coeff)
                if v is None:
                    sys.exit("%s %s low rank %d: %s" % (element, base_name, k + 1, why))
                vals = v["values"]
                # the stock copy's look, rank 1's visual and icon, are reused
                vals[F["SpellVisual"]] = r1["visual"]["id"]
                if v["icon"]["id"] != r1["icon"]["id"]:
                    sys.exit("%s %s: icon %d, stock copy has %d" % (element, base_name,
                                                                     v["icon"]["id"], r1["icon"]["id"]))
                s = list(r1["sla"])
                s[0] = SLA_BASE + i * PER_LINE + elem["idx"] * 16 + k
                s[2] = block + k
                s[9] = 0
                s[8] = block + k + 1 if k + 1 < len(low) else r1["id"]
                built.append(dict(id=block + k, first=block, line=r1["first"], base=r["id"],
                                  level=r["level"], rank=k + 1, values=vals, sla=s,
                                  name=v["name"], rank_text="Rank %d" % (k + 1),
                                  description=v["description"], tooltip=v["tooltip"],
                                  client_base=r1["id"],
                                  fields={kk: vv for kk, vv in enumerate(vals)
                                          if kk not in range(136, 204) and vv != r1_values[kk]}))
            spells.extend(built)
            lines.append((r1["first"], block))

    # the rune spells on the Runeforging line, and what they ask of a weapon
    runeforge = []
    for r in range(sla.rows):
        if sla.u(r, 1) != SKILL_RUNEFORGING:
            continue
        sid = sla.u(r, 2)
        row = spell.row_of(sid)
        if row is None:
            continue
        if any(spell.u(row, F["Effect"] + e) == E_ENCHANT_ITEM for e in range(3)) \
                and spell.u(row, F["BaseLevel"]) > 1:
            runeforge.append(sid)
    runeforge.sort()

    # core rows the low chains need copies of
    script_rows, bonus_rows = [], []
    for line_first, low_first in lines:
        if line_first not in chains:          # an elemental line: no core rows of its own
            continue
        for name in scripts.get(-line_first, []):
            script_rows.append((-low_first, name))
        stock_bonus_row = bonus.get(line_first)
        if stock_bonus_row:
            for sp in (s for s in spells if s["first"] == low_first):
                bonus_rows.append((sp["id"],) + stock_bonus_row[:4]
                                  + ("%s (low rank %d)" % (stock_bonus_row[4], sp["rank"]),))

    gen = generation_id(spells, runeforge)
    write_sql(args.out_sql, spells, lines, script_rows, bonus_rows, gen)
    write_manifest(args.out_manifest, spells, runeforge, gen)
    print("wrote %s" % os.path.normpath(args.out_sql))
    print("wrote %s" % os.path.normpath(args.out_manifest))
    print("  generation %s: %d rows on %d chains, %d rune spells opened"
          % (gen, len(spells), len(lines), len(runeforge)))
    for line in LINES:
        rows = [s for s in spells if s["first"] == SPELL_BASE + LINES.index(line) * PER_LINE]
        e = line["slots"][0]
        print("  %-16s %s" % (rows[0]["name"], "  ".join(
            "%d:%d" % (s["level"], s["values"][F["EffectBasePoints"] + e] + 1) for s in rows)))
    return 0


def generation_id(spells, runeforge):
    h = hashlib.sha1()
    h.update(json.dumps([[s["id"], s["values"], s["sla"], s["name"], s["rank_text"],
                          s["description"], s["tooltip"]] for s in spells],
                        sort_keys=True, default=str).encode("utf-8"))
    h.update(json.dumps(runeforge, sort_keys=True).encode("utf-8"))
    return h.hexdigest()[:12]


def write_sql(path, spells, lines, script_rows, bonus_rows, gen):
    lo, hi = SPELL_BASE, SPELL_BLOCK_END
    L = [
        "-- mod-classless-wildcard: low ranks for the Death Knight abilities (GENERATED)",
        "--",
        "-- Do not hand-edit: regenerate with data/sql/generators/gen_low_ranks.py, which",
        "-- also writes client-patch/low_ranks_manifest.json from the same run.",
        "--",
        "-- Nine ranks at levels 10 to 50 below each Death Knight ability whose numbers",
        "-- are tied to level, and below the elemental copies of its strikes. They are",
        "-- chains of their own: the core binds four of these abilities' scripts to the",
        "-- stock chain by its first rank, so the low chains carry copies of those",
        "-- bindings and of the stock ranks' spell power, and the module swaps a Hero",
        "-- onto the stock rank at the level it is learned.",
        "--",
        "-- Generation: %s (the client manifest from the same run carries the same id)" % gen,
        "",
        "CREATE TABLE IF NOT EXISTS `cw_ability_low_ranks` (",
        "  `line_first_spell` INT UNSIGNED NOT NULL COMMENT 'rank 1 of the stock line (or its elemental copy)',",
        "  `low_first_spell`  INT UNSIGNED NOT NULL COMMENT 'rank 1 of the low chain below it',",
        "  PRIMARY KEY (`low_first_spell`)",
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='Classless low ranks below a line';",
        "",
        "CREATE TABLE IF NOT EXISTS `cw_ability_low_ranks_meta` (",
        "  `key`   VARCHAR(32) NOT NULL,",
        "  `value` VARCHAR(64) NOT NULL,",
        "  PRIMARY KEY (`key`)",
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='Which generator run the low ranks came from';",
        "REPLACE INTO `cw_ability_low_ranks_meta` (`key`, `value`) VALUES ('generation', '%s');" % gen,
        "",
        "DELETE FROM `spell_dbc` WHERE `ID` BETWEEN %d AND %d;" % (lo, hi),
        "DELETE FROM `skilllineability_dbc` WHERE `ID` BETWEEN %d AND %d;" % (SLA_BASE, SLA_BLOCK_END),
        "DELETE FROM `spell_ranks` WHERE `first_spell_id` BETWEEN %d AND %d;" % (lo, hi),
        "DELETE FROM `spell_script_names` WHERE `spell_id` BETWEEN %d AND %d;" % (-hi, -lo),
        "DELETE FROM `spell_bonus_data` WHERE `entry` BETWEEN %d AND %d;" % (lo, hi),
        "DELETE FROM `cw_ability_low_ranks` WHERE `low_first_spell` BETWEEN %d AND %d;" % (lo, hi),
        "",
        "INSERT INTO `spell_dbc` (%s) VALUES" % ", ".join("`%s`" % c for c in SPELL_DBC_COLUMNS),
    ]
    for n, s in enumerate(spells):
        vals = list(s["values"])
        for first, mask in LOCALE_BLOCKS:
            for k in range(first + 1, mask):
                vals[k] = ""
        vals[F["SpellName"]] = s["name"]
        vals[F["Rank"]] = s["rank_text"]
        vals[F["Description"]] = s["description"]
        vals[F["ToolTip"]] = s["tooltip"]
        L.append("(%s)%s" % (", ".join(sql_literal(x) for x in vals), ";" if n == len(spells) - 1 else ","))
    L.append("")
    L.append("INSERT INTO `skilllineability_dbc` (`ID`, `SkillLine`, `Spell`, `RaceMask`, `ClassMask`, "
             "`ExcludeRace`, `ExcludeClass`, `MinSkillLineRank`, `SupercededBySpell`, `AcquireMethod`, "
             "`TrivialSkillLineRankHigh`, `TrivialSkillLineRankLow`, `CharacterPoints_1`, `CharacterPoints_2`) VALUES")
    for n, s in enumerate(spells):
        L.append("(%s)%s" % (", ".join(str(x) for x in s["sla"]), ";" if n == len(spells) - 1 else ","))
    L.append("")
    L.append("INSERT INTO `spell_ranks` (`first_spell_id`, `spell_id`, `rank`) VALUES")
    for n, s in enumerate(spells):
        L.append("(%d, %d, %d)%s" % (s["first"], s["id"], s["rank"], ";" if n == len(spells) - 1 else ","))
    L.append("")
    if script_rows:
        L.append("-- the stock chains' scripts, bound to each low chain by its first rank")
        L.append("INSERT INTO `spell_script_names` (`spell_id`, `ScriptName`) VALUES")
        for n, (sid, name) in enumerate(script_rows):
            L.append("(%d, %s)%s" % (sid, sql_literal(name), ";" if n == len(script_rows) - 1 else ","))
        L.append("")
    if bonus_rows:
        L.append("-- the stock ranks' spell power and attack power coefficients")
        L.append("INSERT INTO `spell_bonus_data` (`entry`, `direct_bonus`, `dot_bonus`, `ap_bonus`, `ap_dot_bonus`, `comments`) VALUES")
        for n, row in enumerate(bonus_rows):
            L.append("(%d, %r, %r, %r, %r, %s)%s" % (row[0], row[1], row[2], row[3], row[4],
                                                    sql_literal(row[5]), ";" if n == len(bonus_rows) - 1 else ","))
        L.append("")
    L.append("INSERT INTO `cw_ability_low_ranks` (`line_first_spell`, `low_first_spell`) VALUES")
    for n, (line_first, low_first) in enumerate(lines):
        L.append("(%d, %d)%s" % (line_first, low_first, ";" if n == len(lines) - 1 else ","))
    L.append("")
    io.open(path, "w", encoding="utf-8", newline="\n").write("\n".join(L))


def write_manifest(path, spells, runeforge, gen):
    out = dict(version=1, generation=gen, spell_block=[SPELL_BASE, SPELL_BLOCK_END],
               spells=[dict(id=s["id"], first=s["first"], line=s["line"], base=s["client_base"],
                            level=s["level"], rank=s["rank"], name=s["name"], rank_text=s["rank_text"],
                            description=s["description"], tooltip=s["tooltip"],
                            fields={str(k): v for k, v in s["fields"].items()}, sla=s["sla"])
                       for s in spells],
               # BaseLevel (38) to 1: the rune spells take a weapon of any level.
               # The client lets a cast through that the server refuses when
               # the option is off, which costs nothing; the other way round
               # the server would allow a forge the client never sent.
               level_edits=[dict(id=sid, fields={str(F["BaseLevel"]): 1}) for sid in runeforge])
    json.dump(out, io.open(path, "w", encoding="utf-8", newline="\n"), indent=1)


if __name__ == "__main__":
    sys.exit(main())
