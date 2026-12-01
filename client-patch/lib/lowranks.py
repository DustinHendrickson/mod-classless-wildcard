"""The low ranks below the Death Knight abilities, in the player's own tables.

data/sql/generators/gen_low_ranks.py writes low_ranks_manifest.json from the
same run as the server's rows, and two things go into Spell.dbc from it:

  - one row per low rank: a clone of the row the manifest names as its base,
    a stock rank 1 or an elemental copy's rank 1 (which the elemental pass has
    appended by then), with the fields that differ. Its SkillLineAbility row
    files it in the Death Knight tab and names the rank that hides it;
  - BaseLevel 1 on the rune spells on the Runeforging line, which asked for a
    weapon of level 40 or more. The server lowers the same column.

The server teaches the low ranks only with ClasslessWildcard.DeathKnight.
EarlyLevels on, which the installer cannot see, so the stock ranks keep their
own text here; the addon numbers them after the low ranks on a realm that
sends it the low ranks.
"""

from __future__ import annotations

import io
import json
import os
import struct

from .elemental import (FLOAT_FIELDS, SPELL_FIELDS, _ids, _join, _split,
                        append_skill_lines, append_spells)

SPELL = "DBFilesClient\\Spell.dbc"
SKILLLINEABILITY = "DBFilesClient\\SkillLineAbility.dbc"


class LowRanksError(Exception):
    pass


def manifest_path():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "low_ranks_manifest.json")


def load_manifest(path=None):
    path = path or manifest_path()
    with io.open(path, encoding="utf-8") as handle:
        doc = json.load(handle)
    if doc.get("version") != 1:
        raise LowRanksError("low_ranks_manifest.json is version %s, expected 1" % doc.get("version"))
    return doc


def edit_fields(data: bytes, edits):
    """Set numeric fields of existing rows. Returns (bytes, changed)."""
    count, fields, rec, records, strings = _split(data, SPELL_FIELDS, "Spell.dbc")
    ids = _ids(records, rec, count)
    changed = 0
    for e in edits:
        row = ids.get(e["id"])
        if row is None:
            continue
        for key, value in e["fields"].items():
            idx = int(key)
            fmt = "<f" if idx in FLOAT_FIELDS else "<i" if int(value) < 0 else "<I"
            struct.pack_into(fmt, records, row * rec + idx * 4, float(value) if fmt == "<f" else int(value))
        changed += 1
    return _join(count, fields, rec, records, strings), changed


def apply(files, payload: dict, manifest: dict, report: list):
    """Add the low ranks to the patch payload, after the elemental pass (whose
    rows the low elemental ranks are cloned from) and before the client floors
    (which have to see them)."""
    spells = [dict(s, fields=dict(s["fields"])) for s in manifest.get("spells", [])]
    if not spells:
        return payload
    report.append("  low ranks           generation %s: %d rank(s) below the Death Knight "
                  "abilities; the worldserver logs the generation it loaded, and the two must match"
                  % (manifest.get("generation", "unknown"), len(spells)))

    raw = payload[SPELL] if SPELL in payload else files.find(SPELL)[0]
    patched, added, missing = append_spells(raw, spells)
    patched, edited = edit_fields(patched, manifest.get("level_edits", []))
    payload[SPELL] = patched
    report.append("  Spell.dbc        %d low ranks appended, %d rune spells take a weapon of any level"
                  % (added, edited))
    if missing:
        report.append("  Spell.dbc        %d low rank(s) skipped, the rank they copy is not in this "
                      "client: %s" % (len(missing), ", ".join(str(m) for m in sorted(set(missing))[:8])))

    raw = payload[SKILLLINEABILITY] if SKILLLINEABILITY in payload else files.find(SKILLLINEABILITY)[0]
    patched, added = append_skill_lines(raw, spells)
    payload[SKILLLINEABILITY] = patched
    report.append("  SkillLineAbility.dbc  %d low rank rows, filed under their line's tab" % added)
    return payload
