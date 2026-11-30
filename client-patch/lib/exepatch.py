"""Let a 3.3.5a Wow.exe load custom (unsigned) GlueXML / FrameXML.

Replacing an interface file the client signs -- GlueStrings.lua, for the Hero
creation-screen text -- makes the client reject the whole set with "Your login
interface files are corrupt". The fix is the well-known "allow custom interface"
binary patch: it forces the interface signature-scope check to always report the
accepted scope, so modified UI files load.

The byte patterns below are the ones used by the Project Reforged 3.3.5 patcher
(https://github.com/Stormhand-dev/WoW-3.3.5-Patcher---Project-Reforged), which
is in use on a live server. They are applied here only after verifying each one
matches the target exe EXACTLY ONCE, so a client this set does not fit keeps
its own signature check rather than being corrupted. A repack's program that
loads custom files its own way still takes every other change below where its
bytes are found; one that none of this fits is refused. A backup is always
written first, and restore() puts the original back.

Each replacement is the same length as what it replaces (in-place byte edits:
je/jz/jg -> jmp, and `mov eax,1` -> `mov eax,3`), so offsets never move.

One more site rides along: the Death Knight eye glow. 0x4ed900 in build 12340
draws it for class 6, or when the character's face row in CharSections.dbc
carries 0x4 (Death Knight only). The client patch turns that bit into 0x10 so
every class can pick those faces (lib/dbc.py, open_death_knight_appearance),
which would leave a Hero wearing one with ordinary eyes. The test byte becomes
0x14, so either bit lights the eyes. No stock face row has 0x10, so this draws
exactly the faces it drew before.

And the rune readiness gate. The client keeps its own copy of which runes are
up (a mask at 0xc24388, every bit set at login), and only two things ever write
it: the rune list in SMSG_SPELL_GO for a rune-cost spell, and a per-frame check
in 0x728a20 that sets a spent rune's bit once its ready time passes. That check
runs only while the DISPLAYED power is runic power (`cmp ebx, 6` at 0x728aa1),
which is always true for a Death Knight and never for a Hero, whose bar is
mana, rage or energy. So a Hero's runes came back only when the next rune spell
went out and its SPELL_GO carried the server's mask. Spend all six and the
client refuses every rune spell, so no SPELL_GO ever comes, and the runes stay
spent until a relog resets the mask. The jump becomes two NOPs, so the check
runs for whatever bar is shown. It only ever sets bits for runes that were
spent, so a character with no runes is untouched.

And the shaman totem bar. The client files each totem spell under its element
by the spell's tool category (Earth, Air, Fire or Water Totem) when the spell
is learned, and the totem bar (Call of the Elements, the Ancestors and the
Spirits) shows an element only when the player carries that element's totem.
Both read one function, 0x7548f0 "does an item in the bags fit this tool
category", which the cast check, GetTotemInfo, the learn path and the tooltip
all call. A Hero carries no totems, so the client patch would have to clear the
categories for the totems to cast, and then the bar has nothing to show. The
function's tail is rewritten in place (TOTEM_TOOL) so a category of type 2,
the shaman totems in TotemCategory.dbc (2 Earth, 3 Air, 4 Fire, 5 Water, 21
Master Totem) and nothing else, reads as carried. Every other tool (skinning
knife, mining pick, runed rods) still asks the bags. The client patch then
keeps those categories on totem spells (dbc.clear_spell_tools), so the bar
fills; the server never asks for them.

And the class checks a Hero trips over (CLASS_GATES). Every Hero is a Paladin
to the client, so a branch it keeps for another class never runs, however many
of that class's abilities the Hero has. Found by reading the decompiled client
(B:\\code\\wowdecomp, each function tagged with its address):
  - combo points: GetComboPoints("player") answers only a Rogue or a Druid
    (0x611670); the `je` past the class test becomes a `jmp`.
  - regeneration: DoPowerRegen (0x728A20) predicts mana and energy off the
    displayed bar only for a Druid; the class test is dropped, so a Hero's
    other pools tick between server updates instead of stepping.
  - hunter pets: CanGainXP (0x71B630) and GetPetPersonality (0x71F390) treat
    a pet as a hunter pet only when its owner is a Hunter, so a Hero's tamed
    pet had no experience bar and no happiness. They test the pet itself now:
    a hunter pet's power is focus (2), a demon's is mana.
  - minimap tracking: the Stable Master, Ammunition and Poisons entries of
    s_trackingTypes carried class masks (Hunter; Warrior, Hunter, Rogue;
    Rogue); the masks are cleared.
  - feral weapons: the tooltip line "increases attack power by N in Cat,"
    Bear and Moonkin form" and the item comparison sums show only to a Druid;
    the three class tests ask for the Paladin chassis instead, every Hero.
  - reagent waivers: Spell_C_HasNoReagentCost (0x800D60) honours a "no
    reagent" aura only for a spell of the character's own class family, the
    Paladin's, so Decimation and the reagent glyphs (Unburdened Rebirth,
    Levitate, Water Walking...) still said "Missing reagent" and the cast was
    never sent. The family test goes; the server tests the mask alone too.
  - the relic slot: CGItem_C::CanGoInSlot (0x7082B0) lets slot 17 take a relic
    only for a class flagged for one (cleared by dbc.clear_relic_slot), so a
    relic could not be dragged onto it or picked from the flyout. The slot now
    takes what the inventory-type table allows; the server decides.
  - a pool off the main bar: UnitPowerUpdateHandler (0x7234D0) throws away a
    server value at or below the client's own prediction, and nothing lowers
    the prediction of a pool that is not on the bar, so rage and runic power
    earned on the mana bar froze at their peak, and spells read as castable
    with rage the server had already decayed. The guard now applies only to
    health and to the pool on the bar; any other pool takes the server's
    value. It reuses a dead branch (the predictedPower cvar is tested twice).

And the Hero's class color on nameplates (HERO_COLOR): s_classColors
(0xB2DA20, read only by CGNamePlateFrame::UpdateColorDisplay, 0x98EE30) gives
an enemy player's health bar its class color, the Paladin's pink for every
Hero. Its Paladin entry becomes the Hero color, the same one the interface's
RAID_CLASS_COLORS gets (framexml.HERO_RGB).
"""

from __future__ import annotations

import hashlib
import os
import shutil

from .framexml import HERO_RGB

# The stock 3.3.5a build 12340 client (for labelling only; patching does not
# depend on it -- the pattern match is the real gate).
KNOWN_SHA256 = {
    "aa63a5750d60ef16746c686b3d5e26876d98953eab08b1c026cd0faf78e88cb8":
        "3.3.5a build 12340 (Wow.exe)",
}

# Death Knight eye glow, Wow.exe 12340 at 0x4ed93b: the face row lookup
# returned non-null, then the Death Knight-only flag test, then the jump past
# "glow = 1". Only the flag byte changes.
GLOW_SEARCH = "85 C0 74 0A F6 40 1C 04 74 04 C6 45 FF 01"
GLOW_REPLACE = "85 C0 74 0A F6 40 1C 14 74 04 C6 45 FF 01"

# Rune readiness, Wow.exe 12340 at 0x728a94: the active-player GUID compare
# (`cmp edi,eax / jne`, `cmp esi,edx / jne`), then `cmp ebx, 6 / jne` on the
# displayed power type. Only that last jne goes.
RUNE_SEARCH = "E8 F7 AC DA FF 3B F8 75 63 3B F2 75 5F 83 FB 06 75 5A"
RUNE_REPLACE = "E8 F7 AC DA FF 3B F8 75 63 3B F2 75 5F 83 FB 06 90 90"

# (search, replace). `core` patterns must each be present exactly once (or
# already applied) or the exe is refused. Non-core patterns are applied when
# present and skipped when absent -- they cover client revisions this one is not.
# The totem tool, Wow.exe 12340 VA 0x7548f3 to 0x75493f: the bounds checks,
# the row lookup and the bag search, rewritten in the same 77 bytes (the last
# six were int3 padding before the next function at 0x754940). The two bounds
# checks jump to the moved failure block; nothing else jumps into the range.
#
#   test eax,eax / je FAIL          (no row for this category)
#   cmp dword [eax+8],2 / je YES    (type 2: a shaman's totem)
#   ...the stock bag search, as before...
#   FAIL: xor al,al   YES: mov al,1   pop ebp / ret 8
TOTEM_TOOL = [
    (0x353CF3,
     "8B 45 08 8B 15 8C 4C AD 00 3B C2 7C 17 3B 05 88 4C AD 00 7F 0F 2B C2 8B 15 9C 4C AD 00 8B 04 82 85 C0 75 06 32 C0 5D C2 08 00 8B 50 0C 89 55 08 8B 55 0C 8B 40 08 52 6A 01 8D 55 08 52 50 E8 BA F8 FF FF 5D C2 08 00 CC CC CC CC CC CC",
     "8B 45 08 8B 15 8C 4C AD 00 3B C2 7C 36 3B 05 88 4C AD 00 7F 2E 2B C2 8B 15 9C 4C AD 00 8B 04 82 85 C0 74 1F 83 78 08 02 74 1D 8B 50 0C 89 55 08 FF 75 0C 6A 01 8D 55 08 52 FF 70 08 E8 BC F8 FF FF EB 06 32 C0 EB 02 B0 01 5D C2 08 00"),
]

CLASS_GATES = [
    # combo
    (0x210B0F, "8A 40 45 3C 04 74 04 3C 0B 75 42",
     "8A 40 45 3C 04 EB 04 3C 0B 75 42"),
    # regen
    (0x327E69, "80 7A 45 0B 75 1D 85 DB",
     "80 7A 45 0B 90 90 85 DB"),
    # cangainxp
    (0x31AA30, "8B 81 D0 00 00 00 83 B8 14 01 00 00 00 75 03 32 C0 C3 8B 48 2C 8B 50 28 68 4B 4F 00 00 68 10 4B A3 00 6A 10 51 52 E8 55 97 DB FF 83 C4 14 85 C0 74 DD 8B 80 D0 00 00 00 33 C9 80 78 45 03 0F 94 C1 8A C1 C3",
     "8B 81 D0 00 00 00 83 B8 14 01 00 00 00 75 03 32 C0 C3 80 78 47 02 0F 94 C0 C3 CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC CC"),
    # personality
    (0x31E79F, "8B 48 2C 8B 50 28 68 4B",
     "80 78 47 02 75 51 EB 29"),
    # track poisons
    (0x610488, "10 00 00 00",
     "00 00 00 00"),
    # track ammo
    (0x61049C, "1A 00 00 00",
     "00 00 00 00"),
    # track stable
    (0x6104EC, "08 00 00 00",
     "00 00 00 00"),
    # feral tooltip: item stat summary (dps): a Druid's (11), now a Hero's (the Paladin chassis, 2)
    (0x21E893, "80 78 45 0B 75 16",
     "80 78 45 02 75 16"),
    # feral tooltip: item stat summary (scaling): a Druid's (11), now a Hero's (the Paladin chassis, 2)
    (0x21EBAA, "80 7A 45 0B 75 20",
     "80 7A 45 02 75 20"),
    # feral tooltip: the weapon's feral attack power line: a Druid's (11), now a Hero's (the Paladin chassis, 2)
    (0x22AF5E, "80 78 45 0B 0F 85",
     "80 78 45 02 0F 85"),
    # reagent waiver: the jne past `cmp ecx, s_spellClassSet` goes (mask only)
    (0x400199, "75 29 8D 90 44 02 00 00",
     "90 90 8D 90 44 02 00 00"),
    # relic slot: `je` on bypass == relic becomes a `jmp` to the slot-table test
    (0x307728, "0F 84 A5 01 00 00",
     "E9 A6 01 00 00 90"),
    # power sync: keep the prediction guard for health and the bar's own pool only
    #   mov eax,[edi+esi*4+0xFB4] / cmp ecx,eax / jg take / cmp esi,-2 / je keep
    #   mov edx,[edi+0xD0] / movzx edx,byte [edx+0x47] / cmp esi,edx / je keep
    #   jmp take / nop x13
    (0x32294A,
     "83 7A 30 00 74 09 8B 84 B7 B4 0F 00 00 EB 1A 83 FE FE 75 0B 8B 87 D0 00 00 00 8B 40 48 EB 0A 8B 97 D0 00 00 00 8B 44 B2 4C 3B C8 7E 32",
     "8B 84 B7 B4 0F 00 00 39 C1 7F 22 83 FE FE 74 4F 8B 97 D0 00 00 00 0F B6 52 47 39 D6 74 41 EB 0D 90 90 90 90 90 90 90 90 90 90 90 90 90"),
]

# s_classColors[CLASS_PALADIN], in .data (file offset = VA - 0x402000); a
# CImVector is stored blue, green, red, alpha
HERO_COLOR = [
    (0x72BA28, "BA 8C F4 FF",
     "%02X %02X %02X FF" % (HERO_RGB[2], HERO_RGB[1], HERO_RGB[0])),
]

_PATCHES = [
    # signature-scope validation: branches -> always take the accept path,
    # and both "return 1" (reject) sites -> "return 3" (accept).
    ("04 85 C0 74 39 56",                "04 85 C0 EB 39 56",                True),
    ("C0 FF 85 C0 75 05 5E 8B",          "C0 FF 85 C0 EB 05 5E 8B",          True),
    ("B6 C0 FF B8 01 00 00 00",          "B6 C0 FF B8 03 00 00 00",          True),
    ("C0 FF 5F B8 01 00 00 00",          "C0 FF 5F B8 03 00 00 00",          True),
    ("B8 01 00 00 00 7F 12 83 C8 FF F7", "B8 01 00 00 00 EB 12 83 C8 FF F7", True),
    ("C0 5F 83 C0 03 5E 8B E5 5D C3 CC", "C0 5F B8 03 00 00 00 EB ED C3 CC", True),
    # present only on some client revisions; absent on stock 12340.
    ("00 A1 26",                         "00 16 4E",                         False),
    # eye glow: `test byte ptr [eax+0x1c], 4` -> `..., 0x14` on the face row.
    (GLOW_SEARCH,                        GLOW_REPLACE,                       False),
    # runes come back whatever bar is shown: `jne` past the check -> two NOPs.
    (RUNE_SEARCH,                        RUNE_REPLACE,                       False),
]

# Death Knight skins from any face (with lib/dbc.py's filled-in faces).
# Blizzard drew the three Death Knight skins for three faces per race and sex,
# and the skin arrows only offer a colour the current face has a row for. The
# client patch gives every face a row at those colours (ids from
# CHARSECTIONS_FILL_FIRST_ID, copies of the nearest drawn face), so the skin
# arrows reach them from any face and never change which face is picked.
#
# The Face arrows (next 0x4eb710, prev 0x4eb990) must behave exactly as stock
# with those copies present, which takes two things:
#
# 1. Their colour count. For each face they ask 0x4f3b10 how many colours the
#    face has and try colour (counter + last chosen skin) % count, storing the
#    result back into the counter (a Blizzard quirk that adds the offset
#    twice). The copies raise an undrawn face's count from 10 to 15, which
#    changes every colour that formula picks and can skip a face outright. A
#    replacement for 0x4f3b10 at those two calls (C) returns the same count but
#    drops trailing copies and empty slots, so each face gets its stock count
#    and the copies, all at the top, are never tried.
#
#       C: slot = table + ((sex + race*2)*5 + section)*8
#          eax = 0; if var >= [slot] return
#          entry = [slot+4] + var*8; eax = [entry]; list = [entry+4]
#          if !list return 0
#          while eax > 0: row = list[eax-1]
#                         if row && [row] < 30000 return eax
#                         eax--
#
# 2. "Does the face it found also fit the skin on screen", which reads that
#    one face row directly (`mov ecx,[ebp-8]; mov edx,[ebx+0x1c]`, then the
#    gate 0x4f39a0). A call to B loads the same two registers and zeroes the
#    flags when the row is a copy, so the gate refuses it and the arrow moves to
#    a skin the face was drawn for, as stock does.
#
#       B: mov ecx,[ebp-8] / mov edx,[ebx+0x1c] / cmp dword [ebx],30000 /
#          jb +2 / xor edx,edx / ret
#
# C (76 bytes) sits in .text's file slack, the 77 zero bytes between the last
# instruction (VA 0x9de3b3) and the end of the section's raw data, and .text's
# VirtualSize is raised to its raw size so the loader maps it. B (17 bytes)
# sits in the int3 padding between a `ret` at 0x9296a1 and the function at
# 0x9296c0, which nothing jumps into. The calls are relative, so every part is
# checked at its build 12340 file offset and the eight are applied, detected
# and reverted together or not at all.
FILL_FIRST_ID = 30000      # must equal dbc.CHARSECTIONS_FILL_FIRST_ID
_TEXT_TAIL = "6A 00 6A FE 68 50 EB B2 00 50 E8 EE 01 D9 FF C3"
_TEXT_HEADER = (0x208, "2E 74 65 78 74 00 00 00 B3 D3 5D 00",
                       "2E 74 65 78 74 00 00 00 00 D4 5D 00")
_FACE_COUNT = ("8B 44 24 0C 8B 4C 24 08 8D 04 48 8D 04 80 03 44 24 10 8B 4C 24 04 "
               "8D 0C C1 8B 54 24 14 31 C0 3B 11 73 28 8B 49 04 8D 0C D1 8B 01 8B "
               "49 04 85 C9 74 17 85 C0 7E 15 8B 54 81 FC 85 D2 74 08 81 3A 30 75 "
               "00 00 72 05 48 EB E9 31 C0 C3")
_FACE_FITS = "8B 4D F8 8B 53 1C 81 3B 30 75 00 00 72 02 31 D2 C3"
FACE_ARROW = [
    # (file offset, stock bytes, patched bytes)
    _TEXT_HEADER,
    (0x5DD7A3, _TEXT_TAIL + " 00" * 77,
               _TEXT_TAIL + " " + _FACE_COUNT + " 00"),
    (0x528AA2, "CC" + " CC" * 29,
               "CC CC " + _FACE_FITS + " CC" * 11),
    # Face next / prev: the colour count for a face -> C
    (0xEAB81, "E8 8A 83 00 00 8B C8 83 C4 14 33 FF 85 C9 89 4D F4 0F 8E D0",
              "E8 2D 2C 4F 00 8B C8 83 C4 14 33 FF 85 C9 89 4D F4 0F 8E D0"),
    (0xEAE01, "E8 0A 81 00 00 8B C8 83 C4 14 33 FF 85 C9 89 4D F4 0F 8E D0",
              "E8 AD 29 4F 00 8B C8 83 C4 14 33 FF 85 C9 89 4D F4 0F 8E D0"),
    # Face next / prev: "does it fit the skin on screen" -> B
    (0xEACFB, "8B 4D F8 8B 53 1C 51 52 E8 98 80 00 00 83 C4 08 84 C0 74 53",
              "E8 A4 DD 43 00 90 51 52 E8 98 80 00 00 83 C4 08 84 C0 74 53"),
    (0xEAF79, "8B 4D F8 8B 53 1C 51 52 E8 1A 7E 00 00 83 C4 08 84 C0 74 53",
              "E8 26 DB 43 00 90 51 52 E8 1A 7E 00 00 83 C4 08 84 C0 74 53"),
]

# Shipped briefly (b685c7a) and replaced: the skin arrows switched to a drawn
# face when the current one had no art, and never switched back. Kept so an
# exe that has it is put back to stock before FACE_ARROW goes on.
_LEGACY_SKIN_FACE_CAVE = (
    "8B 45 F8 85 C0 75 42 53 6A 3F 5B 6A 00 57 53 6A 01 FF 76 1C FF 76 18 "
    "FF 35 64 B8 B6 00 E8 CB 57 B1 FF 89 45 F8 85 C0 74 0D FF 75 FC FF 70 1C "
    "E8 B9 55 B1 FF 84 C0 8D 65 DC 75 07 4B 79 CD 31 C0 5B C3 89 5E 2C 8B 45 "
    "F8 5B 85 C0 C3")
_LEGACY_ARROW = "74 35 8B 55 FC 8B 40 1C 52 50 E8 %s 00 00 83 C4 08 84 C0 74 21 83 7D 08 02 74 %s"
LEGACY_SKIN_FACE = [
    _TEXT_HEADER,
    (0x5DD7A3, _TEXT_TAIL + " 00" * 77,
               _TEXT_TAIL + " " + _LEGACY_SKIN_FACE_CAVE + " 00"),
    (0xEA61A, "8B 45 F8 85 C0 " + _LEGACY_ARROW % ("72 87", "39"),
              "E8 94 31 4F 00 " + _LEGACY_ARROW % ("72 87", "39")),
    (0xEA75B, "8B 45 F8 85 C0 " + _LEGACY_ARROW % ("31 86", "3A"),
              "E8 53 30 4F 00 " + _LEGACY_ARROW % ("31 86", "3A")),
]


def _group_state(data, group):
    """'apply' when every part is stock at its offset, 'done' when every part
    is patched, otherwise 'absent' (another build, or a mix): left alone."""
    states = set()
    for offset, search, replace in group:
        sb, rb = _bytes(search), _bytes(replace)
        here = bytes(data[offset:offset + len(sb)])
        states.add("apply" if here == sb else "done" if here == rb else "absent")
    return states.pop() if len(states) == 1 and "absent" not in states else "absent"


def _group_write(data, group, patched):
    for offset, search, replace in group:
        new = _bytes(replace if patched else search)
        data[offset:offset + len(new)] = new


def _face_arrow_state(data):
    """FACE_ARROW's state, reading an exe that still has the legacy skin-arrow
    routine as one it can be applied to (apply() takes that out first)."""
    if _group_state(data, LEGACY_SKIN_FACE) == "done":
        return "apply"
    return _group_state(data, FACE_ARROW)


UNPATCHED = "unpatched"
PATCHED = "patched"
UNKNOWN = "unknown"


def _bytes(hex_str):
    return bytes.fromhex(hex_str.replace(" ", ""))


def _count(data, needle):
    n = 0
    start = 0
    while True:
        i = data.find(needle, start)
        if i < 0:
            return n
        n += 1
        start = i + 1


def sha256(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_path(exe) -> str:
    return str(exe) + ".classless-bak"


def _classify(data):
    """Per-pattern state: 'apply' (1 source match), 'done' (already replaced),
    'absent' (neither), or 'ambiguous' (2+ source matches)."""
    result = []
    for search, replace, core in _PATCHES:
        sb, rb = _bytes(search), _bytes(replace)
        src = _count(data, sb)
        if src == 1:
            result.append(("apply", sb, rb, core))
        elif src == 0 and _count(data, rb) >= 1:
            result.append(("done", sb, rb, core))
        elif src == 0:
            result.append(("absent", sb, rb, core))
        else:
            result.append(("ambiguous", sb, rb, core))
    return result


def _signature_ours(states):
    """Is the interface-signature check the one this patch knows, whole?

    A repack's own program (Project Reforged's St0ny build) already loads
    custom files through a bypass of its own, so these patterns are absent
    there. Everything else in this file is still found at its offsets on such a
    build and is applied without them."""
    core = [st for (st, sb, rb, is_core) in states if is_core]
    return bool(core) and all(st in ("apply", "done") for st in core)


def _wanted(sb, ours, looks):
    """Does this run write this _PATCHES entry? The signature set (and its
    revision-only extra, too short to trust on a build the set does not fit)
    only on a check that is ours; the eye glow only beside the face rows it
    reads; rune readiness always."""
    if sb == _bytes(GLOW_SEARCH):
        return looks
    if sb == _bytes(RUNE_SEARCH):
        return True
    return ours


def _hero_changes_in(data, states):
    """Has an earlier run already put any Hero change into this exe?"""
    rune = _bytes(RUNE_SEARCH)
    return any(st == "done" for (st, sb, rb, core) in states if sb in (rune, _bytes(GLOW_SEARCH))) \
        or any(_group_state(data, group) == "done"
               for group in (FACE_ARROW, TOTEM_TOOL, CLASS_GATES, HERO_COLOR))


def looks_supported(exe, will_patch=True):
    """Will this Wow.exe have the eye glow and Face arrow fixes that the Death
    Knight looks in CharSections.dbc need? Both already in place, or both
    found and about to be applied."""
    with open(exe, "rb") as handle:
        data = handle.read()
    glow = _bytes(GLOW_SEARCH)
    glow_state = next(st for (st, sb, rb, core) in _classify(data) if sb == glow)
    ready = ("apply", "done") if will_patch else ("done",)
    return glow_state in ready and _face_arrow_state(data) in ready


def inspect(exe):
    """Return (state, None, sha256, label). state is one of the module consts."""
    with open(exe, "rb") as handle:
        data = handle.read()
    digest = hashlib.sha256(data).hexdigest()
    label = KNOWN_SHA256.get(digest)

    states = _classify(data)
    core = [s for s in states if s[3]]
    if any(st == "ambiguous" for st, *_ in core):
        return UNKNOWN, None, digest, label
    ours = _signature_ours(states)
    # any site still waiting, core or not (a client patched before the eye
    # glow site existed), means apply() has work to do
    if any(st == "apply" and _wanted(sb, ours, True) for st, sb, rb, _c in states) \
            or _face_arrow_state(data) == "apply" \
            or _group_state(data, TOTEM_TOOL) == "apply" \
            or _group_state(data, CLASS_GATES) == "apply" \
            or _group_state(data, HERO_COLOR) == "apply":
        return UNPATCHED, None, digest, label
    if ours or _hero_changes_in(data, states):
        return PATCHED, None, digest, label
    return UNKNOWN, None, digest, label


def apply(exe, looks=True):
    """Apply the interface-signature bypass and the Hero changes. Returns a
    summary line.

    Each change goes in where its own bytes are found. The signature bypass
    needs this patch's whole set; a client whose program already loads custom
    files its own way keeps that, and still takes every other change that
    matches. looks=False leaves the eye glow and Face arrow fixes out, because
    CharSections.dbc was not edited, and takes an earlier install's eye glow
    back out: on a table whose faces carry 0x10 it lit every face."""
    with open(exe, "rb") as handle:
        data = bytearray(handle.read())
    digest = hashlib.sha256(bytes(data)).hexdigest()

    states = _classify(data)

    # refuse a client the core set does not cleanly fit
    for (st, sb, rb, core) in states:
        if core and st == "ambiguous":
            raise RuntimeError(
                "the interface-signature check appears more than once in this "
                "Wow.exe, so it was not touched. This binary is not one the "
                "known patch fits; nothing was written.")
    ours = _signature_ours(states)

    glow = _bytes(GLOW_SEARCH)
    glow_state = next(st for (st, sb, rb, core) in states if sb == glow)
    # as restore() does: only where the patched form is the one match
    unglow = not looks and glow_state == "done" and _count(data, _bytes(GLOW_REPLACE)) == 1
    if looks:
        glow_note = {"apply": "; Death Knight eye glow follows the face",
                     "done": "; Death Knight eye glow already follows the face",
                     }.get(glow_state, "; eye glow site not found, left alone")
    else:
        glow_note = ("; Death Knight eye glow fix taken out, the face table is the client's own"
                     if unglow else "; eye glow left alone, the face table is the client's own")

    rune = _bytes(RUNE_SEARCH)
    rune_state = next(st for (st, sb, rb, core) in states if sb == rune)
    glow_note += {"apply": "; spent runes come back on any power bar",
                  "done": "; spent runes already come back on any power bar",
                  }.get(rune_state, "; rune readiness site not found, left alone")

    skin_state = _face_arrow_state(data) if looks else "skipped"
    glow_note += {"apply": "; Death Knight skins reachable from any face",
                  "done": "; Death Knight skins already reachable from any face",
                  "skipped": "",
                  }.get(skin_state, "; face arrow sites not found, left alone")

    totem_state = _group_state(data, TOTEM_TOOL)
    glow_note += {"apply": "; the totem bar works without totems",
                  "done": "; the totem bar already works without totems",
                  }.get(totem_state, "; totem tool site not found, left alone")

    gates_state = _group_state(data, CLASS_GATES)
    glow_note += {"apply": "; class checks opened for Heroes (combo points, regen, hunter pets, tracking, reagents, relics, power sync)",
                  "done": "; class checks already opened for Heroes",
                  }.get(gates_state, "; class check sites not found, left alone")

    color_state = _group_state(data, HERO_COLOR)
    glow_note += {"apply": "; nameplates show the Hero class color",
                  "done": "; nameplates already show the Hero class color",
                  }.get(color_state, "; nameplate color site not found, left alone")

    pending = any(st == "apply" and _wanted(sb, ours, looks) for (st, sb, rb, core) in states) \
        or unglow or skin_state == "apply" or totem_state == "apply" \
        or gates_state == "apply" or color_state == "apply"
    if not pending:
        if not ours and not _hero_changes_in(data, states):
            raise RuntimeError(
                "could not find the interface-signature check or any of the Hero "
                "changes in this Wow.exe (sha256 %s). It is not the client this "
                "patch knows, so nothing was written. If your client already "
                "loads custom interface files, it does not need this."
                % digest[:16])
        if not ours:
            return "loads custom interface files its own way%s; left alone" % glow_note
        return "already accepts custom interface files%s; left alone" % glow_note

    backup = backup_path(exe)
    if not os.path.exists(backup):
        shutil.copy2(exe, backup)

    applied = 0
    for (st, sb, rb, core) in states:
        if st == "apply" and sb != glow and _wanted(sb, ours, looks):
            i = data.find(sb)
            data[i:i + len(sb)] = rb
            if sb != rune:
                applied += 1
    if glow_state == "apply" and looks:
        i = data.find(glow)
        data[i:i + len(glow)] = _bytes(GLOW_REPLACE)
    if unglow:
        i = data.find(_bytes(GLOW_REPLACE))
        data[i:i + len(glow)] = glow
    if skin_state == "apply":
        if _group_state(data, LEGACY_SKIN_FACE) == "done":
            _group_write(data, LEGACY_SKIN_FACE, patched=False)
        _group_write(data, FACE_ARROW, patched=True)
    if totem_state == "apply":
        _group_write(data, TOTEM_TOOL, patched=True)
    if gates_state == "apply":
        _group_write(data, CLASS_GATES, patched=True)
    if color_state == "apply":
        _group_write(data, HERO_COLOR, patched=True)

    with open(exe, "wb") as handle:
        handle.write(bytes(data))

    # a client an earlier install already patched has a hash of its own, so
    # only call the build unrecognised when the interface sites were found here
    note = "" if KNOWN_SHA256.get(digest) or not applied else \
        " (unrecognised build, but the patch sites matched exactly)"
    if not ours:
        head = "loads custom interface files its own way, kept as it is"
    else:
        head = ("patched %d site(s) to accept custom interface files" % applied
                if applied else "already accepts custom interface files")
    return "%s%s%s (backup: %s)" \
        % (head, glow_note, note, os.path.basename(backup))


def has_changes(exe) -> bool:
    """Would restore() undo anything? A backup, or any patched pattern in place.

    Not the same as inspect() != UNPATCHED: an exe with the interface sites
    done and the eye glow site still waiting reads as UNPATCHED, yet restoring
    it reverts the interface sites.
    """
    if os.path.isfile(backup_path(exe)):
        return True
    with open(exe, "rb") as handle:
        data = handle.read()
    return _group_state(data, FACE_ARROW) == "done" or \
        _group_state(data, LEGACY_SKIN_FACE) == "done" or \
        _group_state(data, TOTEM_TOOL) == "done" or \
        _group_state(data, CLASS_GATES) == "done" or \
        _group_state(data, HERO_COLOR) == "done" or \
        any(_count(data, _bytes(replace)) == 1
            and _count(data, _bytes(search)) == 0
            for search, replace, _core in _PATCHES)


def restore(exe):
    """Put the original exe back. Returns a summary line."""
    backup = backup_path(exe)
    if os.path.isfile(backup):
        shutil.copy2(backup, exe)
        os.remove(backup)
        return "restored from %s" % os.path.basename(backup)

    # no backup: reverse the byte edits in place if they are present
    with open(exe, "rb") as handle:
        data = bytearray(handle.read())
    reverted = 0
    for search, replace, _core in _PATCHES:
        sb, rb = _bytes(search), _bytes(replace)
        # only reverse when the patched form is uniquely present and the
        # original is not, to avoid touching an unrelated match
        if _count(data, rb) == 1 and _count(data, sb) == 0 and sb != rb:
            i = data.find(rb)
            data[i:i + len(rb)] = sb
            reverted += 1
    for group in (FACE_ARROW, LEGACY_SKIN_FACE, TOTEM_TOOL, CLASS_GATES, HERO_COLOR):
        if _group_state(data, group) == "done":
            _group_write(data, group, patched=False)
            reverted += len(group)
    if not reverted:
        return "was not patched; left alone"
    with open(exe, "wb") as handle:
        handle.write(bytes(data))
    return "reverted %d patch site(s) in place (no backup was present)" % reverted
