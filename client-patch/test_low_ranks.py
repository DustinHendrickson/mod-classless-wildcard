#!/usr/bin/env python3
"""Check the Death Knight low ranks against extracted DBCs, no client needed.

    python3 test_low_ranks.py [--dbc "B:/New folder/dbc"]

Reads low_ranks_manifest.json and cw_spells_low_ranks.sql (gen_low_ranks.py
writes both) and holds them to what the low ranks promise: nine ranks from 10
to 50 under each line, numbers that rise with level and stay below the stock
rank 1, nothing changed but the level-tied values, a spellbook row that gives
way to the stock rank, the stock ranks numbered after them, the core's scripts
and spell power copied to each chain. Then it runs the client step on real
Spell and SkillLineAbility tables (the elemental rows appended first, as the
installer does) and reads the rows back. Exits non-zero on any failure.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, os.pardir, "data", "sql", "generators"))

from lib import elemental, lowranks  # noqa: E402
import gen_low_ranks as gen  # noqa: E402
from gen_elemental_variants import F, Dbc, spell_values  # noqa: E402

SQL = os.path.join(HERE, os.pardir, "data", "sql", "db-world", "cw_spells_low_ranks.sql")
FAILURES = []


def check(label, condition, detail=""):
    print("  [%s] %s%s" % ("ok  " if condition else "FAIL", label, (" -- " + detail) if detail else ""))
    if not condition:
        FAILURES.append(label)


def cstr(strings, off):
    end = strings.find(b"\0", off)
    return strings[off:end].decode("utf-8", "replace") if end >= 0 else ""


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dbc", default=gen.DEFAULT_DBC)
    args = ap.parse_args(argv)

    doc = lowranks.load_manifest()
    sql = io.open(SQL, encoding="utf-8").read()
    spell = Dbc(os.path.join(args.dbc, "Spell.dbc"))
    elem = elemental.load_manifest()
    spells = doc["spells"]
    by_first = {}
    for s in spells:
        by_first.setdefault(s["first"], []).append(s)
    for chain in by_first.values():
        chain.sort(key=lambda s: s["rank"])

    print("== the chains")
    check("the manifest and the SQL come from one run",
          ("'generation', '%s'" % doc["generation"]) in sql, doc["generation"])
    strike_firsts = {45462, 45902, 49998, 49020}
    variants_per_strike = {}
    for v in elem["variants"]:
        if v["rank"] == 1 and v["base"] in strike_firsts:
            variants_per_strike[v["base"]] = variants_per_strike.get(v["base"], 0) + 1
    expected = len(gen.LINES) + sum(variants_per_strike.values())
    check("one low chain per line and per elemental copy of a strike",
          len(by_first) == expected, "%d chains, %d expected" % (len(by_first), expected))
    bad_levels = [f for f, c in by_first.items() if [s["level"] for s in c] != gen.LEVELS]
    check("every chain is nine ranks at levels %s" % gen.LEVELS, not bad_levels, "%s" % bad_levels[:3])
    bad_ids = [s["id"] for s in spells if not gen.SPELL_BASE <= s["id"] <= gen.SPELL_BLOCK_END
               or s["id"] != s["first"] + s["rank"] - 1]
    check("ids are consecutive inside the reserved block", not bad_ids, "%s" % bad_ids[:4])
    check("every chain is in spell_ranks and cw_ability_low_ranks",
          all(("(%d, %d, %d)" % (s["first"], s["id"], s["rank"])) in sql for s in spells)
          and all(("(%d, %d)" % (c[0]["line"], f)) in sql for f, c in by_first.items()))

    print("== the numbers")
    stock_rows = {}
    for line in gen.LINES:
        stock_rows[line["first"]] = spell_values(spell, spell.row_of(line["first"]))
    rising, below, extra = [], [], []
    allowed = {F["Id"], F["SpellLevel"], F["BaseLevel"]}
    for i, line in enumerate(gen.LINES):
        chain = by_first[gen.SPELL_BASE + i * gen.PER_LINE]
        stock = stock_rows[line["first"]]
        for e in line["slots"]:
            vals = [int(s["fields"].get(str(F["EffectBasePoints"] + e), stock[F["EffectBasePoints"] + e])) + 1
                    for s in chain]
            if vals != sorted(vals) or vals[0] < 1:
                rising.append((stock[F["SpellName"]], vals))
            if vals[-1] >= stock[F["EffectBasePoints"] + e] + 1:
                below.append((stock[F["SpellName"]], vals[-1], stock[F["EffectBasePoints"] + e] + 1))
        ok = allowed | {F["EffectBasePoints"] + e for e in line["slots"]} \
            | {F["EffectDieSides"] + e for e in line["slots"]}
        if line["first"] == gen.HORN_OF_WINTER:
            ok |= {F["EffectImplicitTargetA"] + 1, 6}
        for s in chain:
            stray = [int(k) for k in s["fields"] if int(k) not in ok]
            if stray:
                extra.append((s["id"], stray))
    check("the level-tied values rise with every rank", not rising, "%s" % rising[:2])
    check("rank 9 stays below the stock rank 1", not below, "%s" % below[:2])
    check("nothing but the level and the level-tied values differs from the stock rank 1",
          not extra, "%s" % extra[:3])
    hw = by_first[gen.SPELL_BASE + [l["first"] for l in gen.LINES].index(gen.HORN_OF_WINTER) * gen.PER_LINE]
    check("Horn of Winter carries the core's fix (effect 2 untargeted, line of sight ignored)",
          all(int(s["fields"].get(str(F["EffectImplicitTargetA"] + 1), -1)) == 0
              and int(s["fields"].get("6", 0)) & gen.SPELL_ATTR2_IGNORE_LINE_OF_SIGHT for s in hw))

    print("== the elemental copies")
    stock_variant_r1 = {v["id"]: v for v in elem["variants"] if v["rank"] == 1}
    bad_base, bad_visual = [], []
    for f, chain in by_first.items():
        line = chain[0]["line"]
        if line not in stock_variant_r1:
            continue
        r1 = stock_variant_r1[line]
        for s in chain:
            if s["base"] != r1["id"] or s["name"] != r1["name"]:
                bad_base.append(s["id"])
            if int(s["fields"].get(str(F["SpellVisual"]), r1["fields"].get(str(F["SpellVisual"]), 0))) \
                    != r1["visual"]["id"]:
                bad_visual.append(s["id"])
    check("each copy's low ranks clone its rank 1 and keep its name", not bad_base, "%s" % bad_base[:4])
    check("and its look", not bad_visual, "%s" % bad_visual[:4])

    print("== the spellbook")
    bad_sla = []
    for f, chain in by_first.items():
        for k, s in enumerate(chain):
            nxt = chain[k + 1]["id"] if k + 1 < len(chain) else chain[0]["line"]
            if s["sla"][2] != s["id"] or s["sla"][8] != nxt or s["sla"][9] != 0 \
                    or not gen.SLA_BASE <= s["sla"][0] <= gen.SLA_BLOCK_END:
                bad_sla.append(s["id"])
    check("each rank's row gives way to the next, the last to the stock rank 1, never handed out free",
          not bad_sla, "%s" % bad_sla[:4])
    retitled = {r["id"]: r["rank_text"] for r in doc["retitles"]}
    missing = []
    chains = gen.stock_chains(os.path.join(gen.DEFAULT_CORE, "data", "sql", "base", "db_world"))
    for line in gen.LINES:
        for n, sp in enumerate(chains[line["first"]]):
            if retitled.get(sp) != "Rank %d" % (len(gen.LEVELS) + n + 1):
                missing.append(sp)
    low_lines = {c[0]["line"] for c in by_first.values()}
    for v in elem["variants"]:
        if v["first"] in low_lines and retitled.get(v["id"]) != "Rank %d" % (len(gen.LEVELS) + v["rank"]):
            missing.append(v["id"])
    check("the stock ranks read Rank 10 and up, after the low ones", not missing, "%s" % missing[:4])
    check("the low ranks read Rank 1 to Rank 9",
          all(s["rank_text"] == "Rank %d" % s["rank"] for s in spells))

    print("== the core's rows")
    for first, name in ((47541, "spell_dk_death_coil"), (49998, "spell_dk_death_strike"),
                        (48721, "spell_dk_blood_boil"), (43265, "spell_dk_death_and_decay")):
        low = gen.SPELL_BASE + [l["first"] for l in gen.LINES].index(first) * gen.PER_LINE
        check("%s is bound to its low chain" % name, ("(%d, '%s')" % (-low, name)) in sql)
    for first in (45477, 48721):
        low = gen.SPELL_BASE + [l["first"] for l in gen.LINES].index(first) * gen.PER_LINE
        check("%d's spell power reaches every low rank" % first,
              all(re.search(r"\(%d, " % (low + k), sql) for k in range(len(gen.LEVELS))))
    check("the rune spells take a weapon of any level",
          doc["level_edits"] and all(e["fields"] == {str(F["BaseLevel"]): 1} for e in doc["level_edits"]),
          "%d spells" % len(doc["level_edits"]))

    print("== the client step")
    sp_raw = open(os.path.join(args.dbc, "Spell.dbc"), "rb").read()
    sla_raw = open(os.path.join(args.dbc, "SkillLineAbility.dbc"), "rb").read()
    variants = [dict(v, fields=dict(v["fields"])) for v in elem["variants"]]
    sp_raw, _added, _missing = elemental.append_spells(sp_raw, variants)
    payload = {lowranks.SPELL: sp_raw, lowranks.SKILLLINEABILITY: sla_raw}
    report = []
    lowranks.apply(None, payload, doc, report)
    data = payload[lowranks.SPELL]
    count, fields, rec, strsize = struct.unpack_from("<4I", data, 4)
    strings = data[20 + count * rec:]
    rows = {struct.unpack_from("<I", data, 20 + i * rec)[0]: 20 + i * rec for i in range(count)}
    absent = [s["id"] for s in spells if s["id"] not in rows]
    check("every low rank is in the patched Spell.dbc", not absent, "%s" % absent[:4])
    wrong = []
    for s in spells[:: max(1, len(spells) // 40)]:
        at = rows.get(s["id"])
        if at is None:
            continue
        for key, value in s["fields"].items():
            idx = int(key)
            got = struct.unpack_from("<f" if idx in elemental.FLOAT_FIELDS else "<i", data, at + idx * 4)[0]
            if abs(got - value) > 1e-4:
                wrong.append((s["id"], idx, got, value))
        if cstr(strings, struct.unpack_from("<I", data, at + F["Rank"] * 4)[0]) != s["rank_text"]:
            wrong.append((s["id"], "rank text"))
    check("the rows read back as the manifest wrote them", not wrong, "%s" % wrong[:3])
    misread = [r["id"] for r in doc["retitles"] if r["id"] in rows
               and cstr(strings, struct.unpack_from("<I", data, rows[r["id"]] + F["Rank"] * 4)[0]) != r["rank_text"]]
    check("the stock ranks read back renumbered", not misread, "%s" % misread[:4])
    unedited = [e["id"] for e in doc["level_edits"]
                if struct.unpack_from("<I", data, rows[e["id"]] + F["BaseLevel"] * 4)[0] != 1]
    check("the rune spells read back at BaseLevel 1", not unedited, "%s" % unedited[:4])
    sla = payload[lowranks.SKILLLINEABILITY]
    n, _f, srec, _s = struct.unpack_from("<4I", sla, 4)
    sla_spells = {struct.unpack_from("<I", sla, 20 + i * srec + 8)[0] for i in range(n)}
    check("every low rank has its spellbook row", all(s["id"] in sla_spells for s in spells))

    print()
    if FAILURES:
        print("%d check(s) failed" % len(FAILURES))
        return 1
    print("all low rank checks pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
