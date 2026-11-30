"""The DBC edits the classless client patch needs.

ChrClasses.dbc         - what every class is called on screen, and that it has
                         a ranged slot rather than a relic slot.
CharBaseInfo.dbc       - which race/class pairs the creation screen offers.
SkillRaceClassInfo.dbc - which class skill lines the client accepts for the
                         character.
SkillLineAbility.dbc   - which class each class spell belongs to, which is
                         what actually decides the spellbook's tab set.
Spell.dbc              - the class tool a spell demands before it may be cast,
                         and the icon of a stock spell a Hero holds differently.
CharSections.dbc       - the Death Knight skin colours, faces and hair colours,
                         opened to every class at creation and the barbershop.

Both are rewritten from the copy already winning in the client's archive stack,
so a community patch's version is preserved rather than reverted.
"""

from __future__ import annotations

import struct

WDBC_MAGIC = b"WDBC"

# ChrClasses.dbc, 3.3.5a build 12340: 60 uint32 fields per record.
#   0      ID
#   3      pet name token (string)
#   4-19   Name_lang, one column per locale (string)
#   20     Name_lang mask
#   21-36  NameFemale_lang        37 mask
#   38-53  NameMale_lang          54 mask
#   55     filename token, e.g. "WARRIOR" (string)  <- class colours and icons
#          key off this, so it must survive untouched
CHRCLASSES_FIELDS = 60
CHRCLASSES_NAME_COLUMNS = list(range(4, 20))
CHRCLASSES_NAME_FEMALE_COLUMNS = list(range(21, 37))
CHRCLASSES_NAME_MALE_COLUMNS = list(range(38, 54))
CHRCLASSES_TOKEN_FIELD = 55
#   57     Flags, a set of class capability bits. Verified against the shipped
#          3.3.5a table, where they partition the classes exactly:
#            0x04  has a pet          Hunter, Warlock
#            0x08  RELIC slot         Paladin, Death Knight, Shaman, Druid
#            0x10  mail or better     Warrior, Paladin, Hunter, DK, Shaman
#            0x20  plate              Warrior, Paladin, Death Knight
#            0x40  hero class         Death Knight
CHRCLASSES_FLAGS_FIELD = 57
CHRCLASSES_FLAG_RELIC_SLOT = 0x08

# 3.3.5a playable races and classes. Race 9 (goblin) and class 10 are absent
# from the client's own tables and stay absent here.
PLAYABLE_RACES = (1, 2, 3, 4, 5, 6, 7, 8, 10, 11)
PLAYABLE_CLASSES = (1, 2, 3, 4, 5, 6, 7, 8, 9, 11)

# SkillRaceClassInfo.dbc, 3.3.5a: 8 uint32 fields per record.
#   0 ID  1 SkillID  2 RaceMask  3 ClassMask  4 Flags  5 MinLevel
#   6 SkillTierID  7 SkillCostIndex
SKILLRACECLASSINFO_FIELDS = 8

# The class skill lines the SERVER already opened to every race and class, in
# data/sql/db-world/cw_world_skillraceclass.sql. The client must be opened the
# same way, because it decides spellbook tabs from its OWN copy of this table:
# a Hero given the Balance skill line by the server still gets no Balance tab
# while the client's table says Balance is for Druids. Keep this in step with
# that SQL -- selftest.py asserts the two sets are identical.
CLASS_SKILL_LINES = (
    6, 8, 26, 38, 39, 43, 44, 45, 46, 50, 51, 54, 55, 56, 78, 96, 118, 120,
    130, 134, 136, 160, 163, 172, 173, 176, 184, 198, 199, 205, 226, 227,
    228, 229, 237, 238, 239, 241, 242, 243, 244, 245, 246, 247, 252, 253,
    254, 255, 256, 257, 258, 260, 262, 263, 264, 267, 268, 269, 272, 273,
    293, 353, 354, 355, 373, 374, 375, 413, 414, 416, 418, 419, 420, 433,
    453, 473, 515, 573, 574, 593, 594, 613, 633, 770, 772, 776,
)
# Appended rows start here, matching the ids the server SQL uses, well clear
# of the client's own (max 970).
CLASS_SKILL_LINES_FIRST_ID = 990000

# SkillLineAbility.dbc, 3.3.5a: 14 uint32 fields per record.
#   0 ID  1 SkillLine  2 Spell  3 RaceMask  4 ClassMask  5 ExcludeRace
#   6 ExcludeClass  7 MinSkillLineRank  8 SupercededBySpell  9 AcquireMethod
#   10 TrivialSkillLineRankHigh  11 TrivialSkillLineRankLow  12 CharacterPoints1
#   13 CharacterPoints2
SKILLLINEABILITY_FIELDS = 14
SKILL_CATEGORY_CLASS = 7

# Spell.dbc, 3.3.5a build 12340: 234 uint32 fields per record. Only the tool
# columns are touched, and they are the two the tooltip's "Tools:" line and the
# client's own cast check are built from:
#   50-51    Totem[2]                 a named item the caster must hold
#   222-223  RequiredTotemCategoryID  a tool category (Earth Totem, Skinning
#                                     Knife, Runeforge) the caster must hold
SPELL_FIELDS = 234
SPELL_TOTEM_COLUMNS = (50, 51, 222, 223)
SPELL_TOTEM_CATEGORY_COLUMNS = (222, 223)
# The shaman totems in TotemCategory.dbc, the categories of type 2: Earth,
# Air, Fire and Water Totem and the Master Totem that is all four. The totem
# bar files a totem spell under its element by these, so they stay on when the
# exe patch makes them read as carried (exepatch.TOTEM_TOOL).
SHAMAN_TOTEM_CATEGORIES = (2, 3, 4, 5, 21)

# How the CLIENT spells "everyone". The server's GetSkillRaceClassInfo treats a
# mask of 0 as a wildcard, and the server SQL uses 0/0 -- but that is the
# server's own convention. The shipped client table has no 0/0 row anywhere;
# Blizzard writes every-class as 0x5FF (all ten playable classes, bit = class-1)
# and every-race as 0x7FF or 0xFFFFFFFF, and the client tests the character's
# own bit. A 0/0 row is therefore invisible to it, which is exactly how the
# first cut of this patch failed: the rows were there and no tab ever drew.
ALL_CLASSES_MASK = 0x5FF
ALL_RACES_MASK = 0xFFFFFFFF


class DbcError(ValueError):
    pass


def parse_header(data: bytes):
    if data[:4] != WDBC_MAGIC:
        raise DbcError("not a WDBC file (magic is %r)" % data[:4])
    record_count, field_count, record_size, string_size = struct.unpack_from(
        "<4I", data, 4)
    if record_size != field_count * 4 and record_size not in (1, 2, 3):
        raise DbcError("record size %d does not match %d fields"
                       % (record_size, field_count))
    return record_count, field_count, record_size, string_size


def read_string(strings: bytes, offset: int) -> str:
    end = strings.find(b"\0", offset)
    if end < 0:
        return ""
    return strings[offset:end].decode("utf-8", "replace")


def rename_all_classes(data: bytes, new_name: str):
    """Point every localized class-name column at a single new name.

    Returns (new_dbc_bytes, [(class_id, old_name), ...]).

    The original string block is kept intact and the new name appended, because
    other columns -- the class token especially -- hold offsets into it.
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != CHRCLASSES_FIELDS:
        raise DbcError(
            "ChrClasses.dbc has %d fields, expected %d. This client build is "
            "not the 3.3.5a layout this patch understands."
            % (field_count, CHRCLASSES_FIELDS))

    records_off = 20
    strings_off = records_off + record_count * record_size
    strings = data[strings_off:strings_off + string_size]

    name_bytes = new_name.encode("utf-8") + b"\0"
    name_offset = len(strings)
    new_strings = bytes(strings) + name_bytes

    columns = (CHRCLASSES_NAME_COLUMNS + CHRCLASSES_NAME_FEMALE_COLUMNS
               + CHRCLASSES_NAME_MALE_COLUMNS)

    records = bytearray(data[records_off:strings_off])
    renamed = []
    for index in range(record_count):
        base = index * record_size
        class_id = struct.unpack_from("<I", records, base)[0]
        old = read_string(strings, struct.unpack_from(
            "<I", records, base + CHRCLASSES_NAME_COLUMNS[0] * 4)[0])
        token = read_string(strings, struct.unpack_from(
            "<I", records, base + CHRCLASSES_TOKEN_FIELD * 4)[0])
        renamed.append((class_id, old, token))
        for column in columns:
            struct.pack_into("<I", records, base + column * 4, name_offset)

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, len(new_strings))
    return header + bytes(records) + new_strings, renamed


def clear_relic_slot(data: bytes):
    """Give every class an ordinary ranged slot instead of a relic slot.

    Slot 17 is the relic slot for Paladins, Death Knights, Shamans and Druids
    (Libram / Sigil / Totem / Idol), and the client never draws a relic on the
    character. On a classless realm every Hero runs one chassis, and the
    default chassis is Paladin -- so a Hero holding a bow or a gun was carrying
    an invisible weapon, with nothing appearing when they shot.

    Clearing ChrClasses flag 0x08 tells the client that slot is an ordinary
    ranged slot, so bows, guns and wands are drawn and the paper doll labels it
    correctly. Cleared on EVERY class, not just the chassis, because the realm
    can be configured onto any of them and each is called "Hero" anyway.

    Returns (new_dbc_bytes, [(class_id, old_flags, new_flags), ...]) listing
    only the classes that actually changed.
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != CHRCLASSES_FIELDS:
        raise DbcError(
            "ChrClasses.dbc has %d fields, expected %d. This client build is "
            "not the 3.3.5a layout this patch understands."
            % (field_count, CHRCLASSES_FIELDS))

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])

    changed = []
    for index in range(record_count):
        base = index * record_size
        class_id = struct.unpack_from("<I", records, base)[0]
        offset = base + CHRCLASSES_FLAGS_FIELD * 4
        flags = struct.unpack_from("<I", records, offset)[0]
        if not (flags & CHRCLASSES_FLAG_RELIC_SLOT):
            continue
        new_flags = flags & ~CHRCLASSES_FLAG_RELIC_SLOT
        struct.pack_into("<I", records, offset, new_flags)
        changed.append((class_id, flags, new_flags))

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + data[strings_off:], changed


# SpellShapeshiftForm.dbc, 3.3.5a: 35 uint32 fields per record; field 19 is
# Flags. 0x1 makes a form a stance (the server's SHAPESHIFT_FLAG_STANCE: spells
# still cast as if unshifted) and 0x2 makes it one the client will not cancel:
# Spell_C_CancelAura (0x802F80) returns before sending CMSG_CANCEL_AURA when
# the form has it, so clicking the active form does nothing. Nothing else in
# the client reads 0x2, and the server never does.
SPELLSHAPESHIFTFORM_FIELDS = 35
SPELLSHAPESHIFTFORM_FLAGS_FIELD = 19
FORM_FLAG_STANCE = 0x1
FORM_FLAG_NO_CANCEL = 0x2


def open_stance_cancel(data: bytes):
    """Let a stance be clicked off, the way a druid form is.

    A Warrior is never out of a stance, so Battle, Defensive and Berserker
    Stance carry the no-cancel flag. A Hero has a normal action bar to go back
    to, and a stance pages it out (its bonus bar), so with one stance and no
    other there was no way back. Clearing 0x2 on the stance forms lets the
    client send the cancel; the server already accepts it (the stance spells
    are positive, not passive, and have no SPELL_ATTR0_NO_AURA_CANCEL).

    Returns (new_dbc_bytes, [form_id, ...]) for the forms that changed.
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != SPELLSHAPESHIFTFORM_FIELDS:
        raise DbcError(
            "SpellShapeshiftForm.dbc has %d fields, expected %d. This client "
            "build is not the 3.3.5a layout this patch understands."
            % (field_count, SPELLSHAPESHIFTFORM_FIELDS))
    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])
    changed = []
    for index in range(record_count):
        base = index * record_size
        offset = base + SPELLSHAPESHIFTFORM_FLAGS_FIELD * 4
        flags = struct.unpack_from("<I", records, offset)[0]
        if (flags & FORM_FLAG_STANCE) and (flags & FORM_FLAG_NO_CANCEL):
            struct.pack_into("<I", records, offset, flags & ~FORM_FLAG_NO_CANCEL)
            changed.append(struct.unpack_from("<I", records, base)[0])
    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + data[strings_off:], changed


# CharSections.dbc, 3.3.5a: 10 uint32 fields per record.
#   0 ID  1 Race  2 Sex  3 BaseSection (0 skin, 1 face, 2 facial hair, 3 hair,
#   4 underwear)  4-6 Texture names  7 Flags  8 VariationIndex  9 ColorIndex
# Flags, read out of Wow.exe 12340: 0x4f3a40 picks a rule from the screen and
# whether the class is 6, and 0x4f39a0 applies it to the row's flags.
#   creation,   any other class   0x1 set, none of 0x4 / 0x8
#   creation,   Death Knight      0x1 set, 0x4 or 0x10 set, no 0x8
#   barbershop, any other class   0x1 or 0x2 set, none of 0x4 / 0x8
#   barbershop, Death Knight      0x1 or 0x2 set, 0x4 or 0x10 set, no 0x8
# So 0x4 is "Death Knight only" and 0x10 is "Death Knight too". Swapping one for
# the other opens a row to every class without taking it from a Death Knight;
# clearing 0x4 alone would. 0x8 is NPC-only and stays shut.
CHARSECTIONS_FIELDS = 10
CHARSECTIONS_FLAGS_FIELD = 7
CHARSECTION_DEATH_KNIGHT_ONLY = 0x04
CHARSECTION_DEATH_KNIGHT_TOO = 0x10


CHARSECTION_SKIN = 0
CHARSECTION_FACE = 1
# The filled-in faces get ids from here up. Wow.exe tells them apart by id:
# lib/exepatch.py's FACE_ARROW routines compare the row id with this number,
# so the two must stay equal (selftest checks). Stock ids end near 14100.
CHARSECTIONS_FILL_FIRST_ID = 30000
# Faces painted by lib/dkfaces.py get ids from here up, below the copies: they
# are real, distinct art, so the Face arrows must offer them.
CHARSECTIONS_GENERATED_FIRST_ID = 20000
CHARSECTION_PLAYER = 0x01


def fill_death_knight_skin_faces(data: bytes, normal_faces=True):
    """Give every face a version at each Death Knight skin colour.

    Run on the STOCK table, before open_death_knight_appearance: the Death
    Knight skins are found by their 0x4 bit, and the copies inherit it so the
    open that follows treats them like Blizzard's own rows.

    Returns (new_dbc_bytes, [(new_id, race, sex, face, colour, source_face)]).

    Blizzard drew the three Death Knight skin colours for only three faces per
    race and sex, and the skin arrows (Wow.exe 0x4eb150 / 0x4eb290) skip a
    colour that has no row for the face currently selected. With a row for
    every face, the skin arrows reach them from any face and never change
    which face is picked: on a Death Knight skin the face shows the nearest
    drawn look, and back on a normal skin it is the player's own face again.
    A glowing-eye face is matched through its normal counterpart (Blizzard
    lists them in the same order after the normal ones). The copies carry the
    source row's flags, so the eye glow stays.

    The Face arrows must not offer these copies, or a Death Knight skin shows
    the same three looks over and over: lib/exepatch.py's FACE_ARROW patch
    makes them skip any face row with an id from CHARSECTIONS_FILL_FIRST_ID up.

    normal_faces=False copies for the glowing-eye faces only: the installer
    passes it when lib/dkfaces.py has painted every normal face in the Death
    Knight tones (add_generated_faces), and falls back to copies for all when
    it cannot.
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != CHARSECTIONS_FIELDS:
        raise DbcError(
            "CharSections.dbc has %d fields, expected %d. This client build is "
            "not the 3.3.5a layout this patch understands."
            % (field_count, CHARSECTIONS_FIELDS))

    records_off = 20
    strings_off = records_off + record_count * record_size
    rows = [struct.unpack_from("<10I", data, records_off + i * record_size)
            for i in range(record_count)]
    if max(row[0] for row in rows) >= CHARSECTIONS_FILL_FIRST_ID:
        raise DbcError(
            "CharSections.dbc already has ids from %d up, where the filled-in "
            "faces go; this is not the stock table."
            % CHARSECTIONS_FILL_FIRST_ID)

    dk_colours = {}   # (race, sex) -> colours of the Death Knight-only skins
    faces = {}        # (race, sex) -> {(face, colour): row}
    for row in rows:
        key = (row[1], row[2])
        if row[3] == CHARSECTION_SKIN and row[7] & CHARSECTION_DEATH_KNIGHT_ONLY:
            dk_colours.setdefault(key, set()).add(row[9])
        if row[3] == CHARSECTION_FACE:
            faces.setdefault(key, {})[(row[8], row[9])] = row

    next_id = CHARSECTIONS_FILL_FIRST_ID
    added = []
    new_rows = []
    for key in sorted(dk_colours):
        table = faces.get(key, {})
        # every face the race offers, read at colour 0
        normal = sorted(f for (f, c), r in table.items()
                        if c == 0 and not r[7] & CHARSECTION_DEATH_KNIGHT_ONLY)
        glowing = sorted(f for (f, c), r in table.items()
                         if c == 0 and r[7] & CHARSECTION_DEATH_KNIGHT_ONLY)
        counterpart = {f: f for f in normal}
        for position, f in enumerate(glowing):
            if normal:
                counterpart[f] = normal[min(position, len(normal) - 1)]
        for colour in sorted(dk_colours[key]):
            drawn = sorted(f for (f, c) in table if c == colour)
            if not drawn:
                continue
            for face in (normal if normal_faces else []) + glowing:
                if (face, colour) in table:
                    continue
                base = counterpart[face]
                source = min(drawn, key=lambda d: (abs(d - base), d))
                src = table[(source, colour)]
                row = list(src)
                row[0] = next_id
                row[8] = face
                new_rows.append(row)
                added.append((next_id, key[0], key[1], face, colour, source))
                next_id += 1

    body = bytearray(data[records_off:strings_off])
    for row in new_rows:
        body += struct.pack("<10I", *row)
    header = WDBC_MAGIC + struct.pack("<4I", record_count + len(new_rows),
                                      field_count, record_size, string_size)
    return header + bytes(body) + data[strings_off:strings_off + string_size], added


def add_generated_faces(data: bytes, faces):
    """Point every normal face at its painted Death Knight-tone textures.

    `faces` is lib/dkfaces.generate()'s list of (race, sex, face, colour,
    lower_path, upper_path). A (face, colour) with no row gets a new one, ids
    from CHARSECTIONS_GENERATED_FIRST_ID; the few Blizzard drew (with the
    Death Knight's painted glowing eyes) are pointed at the painted textures
    instead, so a normal face never glows. Either way the flags become plain
    0x01: every class but the Death Knight sees it (a Death Knight never sees
    normal faces), and the eye glow test (0x14) leaves it alone.

    Run on the stock table after fill_death_knight_skin_faces(normal_faces=
    False), which copies Blizzard's glowing art for the glowing faces first.
    Returns (new_dbc_bytes, added, retextured).
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != CHARSECTIONS_FIELDS:
        raise DbcError(
            "CharSections.dbc has %d fields, expected %d. This client build is "
            "not the 3.3.5a layout this patch understands."
            % (field_count, CHARSECTIONS_FIELDS))
    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])
    strings = bytearray(data[strings_off:strings_off + string_size])
    rows = [struct.unpack_from("<10I", records, i * record_size)
            for i in range(record_count)]
    if any(CHARSECTIONS_GENERATED_FIRST_ID <= r[0] < CHARSECTIONS_FILL_FIRST_ID
           for r in rows):
        raise DbcError("CharSections.dbc already has painted faces")
    index = {(r[1], r[2], r[3], r[8], r[9]): i for i, r in enumerate(rows)}
    offsets = {}

    def string(text):
        if text not in offsets:
            offsets[text] = len(strings)
            strings.extend(text.encode("utf-8") + b"\0")
        return offsets[text]

    next_id = CHARSECTIONS_GENERATED_FIRST_ID
    added = retextured = 0
    new_rows = []
    for race, sex, face, colour, lower, upper in faces:
        lo, up = string(lower), string(upper)
        at = index.get((race, sex, CHARSECTION_FACE, face, colour))
        if at is not None:
            base = at * record_size
            struct.pack_into("<I", records, base + 4 * 4, lo)
            struct.pack_into("<I", records, base + 5 * 4, up)
            struct.pack_into("<I", records, base + CHARSECTIONS_FLAGS_FIELD * 4,
                             CHARSECTION_PLAYER)
            retextured += 1
        else:
            new_rows.append((next_id, race, sex, CHARSECTION_FACE, lo, up, 0,
                             CHARSECTION_PLAYER, face, colour))
            next_id += 1
            added += 1
    if next_id > CHARSECTIONS_FILL_FIRST_ID:
        raise DbcError("too many painted faces for the id range")
    # Everything appended (painted, and the borrowed copies already there)
    # goes at the end as ONE block sorted by race, sex, section, face and
    # colour. The client sizes each race's face list from the LAST run of
    # rows sharing race, sex and section (see client_index_misses): with the
    # copies (faces 12-23) followed by a separate painted block (faces 0-10),
    # Human males were cut to 11 faces and every glowing face disappeared.
    stock_part = bytearray()
    appended = list(new_rows)
    for i in range(record_count):
        row = struct.unpack_from("<10I", records, i * record_size)
        if row[0] >= CHARSECTIONS_GENERATED_FIRST_ID:
            appended.append(row)
        else:
            stock_part += records[i * record_size:(i + 1) * record_size]
    appended.sort(key=lambda r: (r[1], r[2], r[3], r[8], r[9], r[0]))
    for row in appended:
        stock_part += struct.pack("<10I", *row)
    header = WDBC_MAGIC + struct.pack("<4I", record_count + len(new_rows),
                                      field_count, record_size, len(strings))
    return header + bytes(stock_part) + bytes(strings), added, retextured


def client_index_misses(data: bytes):
    """Rows of CharSections.dbc the client can never look up.

    A replay of Wow.exe 0x4f3e00, which indexes the table by race, sex,
    section, variation and colour in three passes over the rows IN FILE ORDER:

      1. a run of rows sharing (race, sex, section) sizes that slot's
         variation list to the run's highest variation + 1; every new run
         replaces the list, so the LAST run decides
      2. likewise a run sharing (race, sex, section, variation) sizes that
         variation's colour list from its highest colour, the last run again
      3. each row is stored only if its variation and colour fit

    Blizzard's own order loses nothing. Returns [(id, race, sex, section,
    variation, colour)] for every row step 3 drops, so appending rows in the
    wrong order shows up here instead of as faces missing in game.
    """
    record_count, field_count, record_size, _strings = parse_header(data)
    rows = [struct.unpack_from("<10I", data, 20 + i * record_size)
            for i in range(record_count)]
    rows = [r for r in rows if r[3] < 5]
    variations, colours = {}, {}
    current, top = None, 0
    for r in rows + [None]:
        key = None if r is None else (r[1], r[2], r[3])
        if current is not None and key != current:
            variations[current] = top + 1
            colours = {k: v for k, v in colours.items() if k[:3] != current}
            top = 0
        if r is None:
            break
        current, top = key, max(top, r[8])
    current, top = None, 0
    for r in rows + [None]:
        key = None if r is None else (r[1], r[2], r[3], r[8])
        if current is not None and key != current:
            if current[3] < variations.get(current[:3], 0):
                colours[current] = top + 1
            top = 0
        if r is None:
            break
        current, top = key, max(top, r[9])
    return [(r[0], r[1], r[2], r[3], r[8], r[9]) for r in rows
            if not (r[8] < variations.get((r[1], r[2], r[3]), 0)
                    and r[9] < colours.get((r[1], r[2], r[3], r[8]), 0))]


def faces_are_stock(data: bytes) -> bool:
    """Do this table's face rows leave 0x10 free, as Blizzard's do?

    The Death Knight eye glow is read from the face row, and lib/exepatch.py
    widens that test from 0x4 to 0x14 once open_death_knight_appearance has
    moved the Death Knight rows to 0x10. No stock face row carries 0x10 (hair,
    facial hair, skin and underwear rows do, faces never), so that is safe on
    Blizzard's table. A repack's table can differ: Project Reforged's ordinary
    faces read 0x11, and with the wider test every face glowed. Such a table is
    left as the client has it.
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != CHARSECTIONS_FIELDS:
        return False
    for index in range(record_count):
        row = struct.unpack_from("<10I", data, 20 + index * record_size)
        if row[3] == CHARSECTION_FACE and row[CHARSECTIONS_FLAGS_FIELD] & CHARSECTION_DEATH_KNIGHT_TOO:
            return False
    return True


def open_death_knight_appearance(data: bytes):
    """Offer the Death Knight's skin colours, faces and hair colours to all.

    Returns (new_dbc_bytes, [(id, race, sex, section, old_flags, new_flags)]).

    Wow.exe 0x4ed900 gives the blue Death Knight eye glow to class 6, or to
    anyone whose face row carries 0x4. Once the bit is gone that test misses,
    so lib/exepatch.py widens it to 0x14.
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != CHARSECTIONS_FIELDS:
        raise DbcError(
            "CharSections.dbc has %d fields, expected %d. This client build is "
            "not the 3.3.5a layout this patch understands."
            % (field_count, CHARSECTIONS_FIELDS))

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])

    changed = []
    for index in range(record_count):
        base = index * record_size
        row = struct.unpack_from("<10I", records, base)
        flags = row[CHARSECTIONS_FLAGS_FIELD]
        if not (flags & CHARSECTION_DEATH_KNIGHT_ONLY):
            continue
        new_flags = ((flags & ~CHARSECTION_DEATH_KNIGHT_ONLY)
                     | CHARSECTION_DEATH_KNIGHT_TOO)
        struct.pack_into("<I", records, base + CHARSECTIONS_FLAGS_FIELD * 4,
                         new_flags)
        changed.append((row[0], row[1], row[2], row[3], flags, new_flags))

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + data[strings_off:], changed


def _open_to_all(row) -> bool:
    """Does this SkillRaceClassInfo row admit every playable race and class?

    Either the client's own all-bits form, or the server's 0 wildcard -- the
    latter so a table someone already patched the old way still reads as open.
    """
    race_ok = row[2] == 0 or (row[2] & 0x7FF) == 0x7FF
    class_ok = row[3] == 0 or (row[3] & ALL_CLASSES_MASK) == ALL_CLASSES_MASK
    return race_ok and class_ok


TALENTTAB_FIELDS = 24
TALENTTAB_CLASSMASK = 20
TALENTTAB_PETMASK = 21
def open_class_skill_lines(data: bytes):
    """Let every class hold every class skill line.

    The client files a spell under a spellbook tab by its skill line, but only
    draws a tab for a line its OWN SkillRaceClassInfo.dbc allows the character's
    class. The server was opened up long ago (cw_world_skillraceclass.sql) so
    a Hero can be given Balance for a rolled Moonfire -- and the client then
    ignored it, because its table still said Balance belongs to Druids. Holy
    drew a tab only because the chassis is a Paladin.

    Mirror the server's intent, in the client's own dialect: for each line in
    CLASS_SKILL_LINES append one row whose RaceMask and ClassMask cover every
    playable race and class the way Blizzard's own universal rows do (see
    ALL_CLASSES_MASK), copying Flags, MinLevel, tier and cost from the line's
    most permissive existing row so nothing else about it changes. Existing
    rows are left untouched and lines that already have an all-comers row are
    skipped, so this is idempotent over an already-patched file.

    Returns (new_dbc_bytes, [skill ids added], [skill ids already open]).
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != SKILLRACECLASSINFO_FIELDS or record_size != SKILLRACECLASSINFO_FIELDS * 4:
        raise DbcError(
            "SkillRaceClassInfo.dbc has %d fields of %d bytes, expected %d of %d. "
            "This client build is not the 3.3.5a layout this patch understands."
            % (field_count, record_size, SKILLRACECLASSINFO_FIELDS,
               SKILLRACECLASSINFO_FIELDS * 4))

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])
    strings = data[strings_off:strings_off + string_size]

    by_skill = {}
    max_id = 0
    for index in range(record_count):
        row = struct.unpack_from("<8I", records, index * record_size)
        by_skill.setdefault(row[1], []).append(row)
        max_id = max(max_id, row[0])

    next_id = max(CLASS_SKILL_LINES_FIRST_ID, max_id + 1)
    added, already = [], []
    for skill in CLASS_SKILL_LINES:
        rows = by_skill.get(skill)
        if not rows:
            continue                      # not in this client's table at all
        if any(_open_to_all(r) for r in rows):
            already.append(skill)
            continue
        # most permissive existing row: fewest restrictions, lowest MinLevel
        base = sorted(rows, key=lambda r: (bin(r[3]).count("1") if r[3] else 0,
                                           r[5]))[0]
        records += struct.pack("<8I", next_id, skill, ALL_RACES_MASK, ALL_CLASSES_MASK,
                               base[4], base[5], base[6], base[7])
        added.append(skill)
        next_id += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count + len(added),
                                      field_count, record_size, string_size)
    return header + bytes(records) + bytes(strings), added, already


def open_class_abilities(data: bytes, skill_categories: dict):
    """Make every class spell belong to every class, for the spellbook's sake.

    The client does NOT build spellbook tabs from the character's skill list,
    nor from SkillRaceClassInfo. It fixes a class's TAB SET from this table:
    the category-7 skill lines that have a row carrying the class's bit. A
    known spell is filed under a tab only if its own row's line is in that set;
    anything else lands in General. That is why a Paladin-chassis Hero saw
    Holy and Protection and nothing else however many lines the server granted:
    Eviscerate's only row says Rogue.

    Setting ClassMask to every class on each class-line row makes every spec
    line part of every class's tab set, so a known spell files under its real
    school. The client hides tabs with nothing in them, so a Hero sees only the
    schools they actually know. The 3130 rows with ClassMask 0 and the handful
    that are race-locked are left exactly as they are.

    `skill_categories` maps skill line id -> SkillLine.categoryId, read from
    the same client.

    Returns (new_dbc_bytes, rows_changed, rows_already_open).
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != SKILLLINEABILITY_FIELDS or record_size != SKILLLINEABILITY_FIELDS * 4:
        raise DbcError(
            "SkillLineAbility.dbc has %d fields of %d bytes, expected %d of %d. "
            "This client build is not the 3.3.5a layout this patch understands."
            % (field_count, record_size, SKILLLINEABILITY_FIELDS,
               SKILLLINEABILITY_FIELDS * 4))

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])

    changed = already = 0
    for index in range(record_count):
        base = index * record_size
        line = struct.unpack_from("<I", records, base + 1 * 4)[0]
        race_mask = struct.unpack_from("<I", records, base + 3 * 4)[0]
        class_mask = struct.unpack_from("<I", records, base + 4 * 4)[0]
        if skill_categories.get(line) != SKILL_CATEGORY_CLASS:
            continue
        if not class_mask or race_mask:
            continue
        if (class_mask & ALL_CLASSES_MASK) == ALL_CLASSES_MASK:
            already += 1
            continue
        struct.pack_into("<I", records, base + 4 * 4, ALL_CLASSES_MASK)
        changed += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + data[strings_off:], changed, already


def clear_spell_tools(data: bytes, class_spells, keep_totem_categories=False):
    """Drop the class tool requirement from every class spell in Spell.dbc.

    Stoneskin Totem asks for an Earth Totem and Mana Tide Totem for a Water
    Totem: relics handed to one class and to nobody else. A Hero draws spells
    from every class and is handed no class's relics, so those spells arrive
    with a red "Tools:" line and refuse to cast. The server clears the same two
    columns on its own copy, unconditionally; clearing them
    here is what takes the line out of the tooltip and stops the client
    refusing the cast before the server ever sees it.

    Only the two tool columns, so a spell that asks for a PLACE keeps asking
    for it: the runeforge enchants still want a runeforge, the same as they do
    for a Death Knight.

    Reagents are left alone: those are vendor goods anyone can buy.

    `class_spells` is the set of spell ids that appear on a category-7
    SkillLineAbility row, so profession and item spells keep their tools.

    `keep_totem_categories`: leave a shaman totem's elemental category on (Earth
    Totem and so on, SHAMAN_TOTEM_CATEGORIES). The totem bar sorts totems into
    their elements by it. Only with the exe patch, which makes those categories
    read as carried (exepatch.TOTEM_TOOL); without it they would refuse to cast.

    Returns (new_dbc_bytes, rows_cleared).
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != SPELL_FIELDS or record_size != SPELL_FIELDS * 4:
        raise DbcError(
            "Spell.dbc has %d fields of %d bytes, expected %d of %d. "
            "This client build is not the 3.3.5a layout this patch understands."
            % (field_count, record_size, SPELL_FIELDS, SPELL_FIELDS * 4))

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])

    cleared = 0
    for index in range(record_count):
        base = index * record_size
        spell_id = struct.unpack_from("<I", records, base)[0]
        if spell_id not in class_spells:
            continue
        touched = False
        for column in SPELL_TOTEM_COLUMNS:
            value = struct.unpack_from("<I", records, base + column * 4)[0]
            if keep_totem_categories and column in SPELL_TOTEM_CATEGORY_COLUMNS \
                    and value in SHAMAN_TOTEM_CATEGORIES:
                continue
            if value:
                struct.pack_into("<I", records, base + column * 4, 0)
                touched = True
        if touched:
            cleared += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + data[strings_off:], cleared


# Overpower on an aura state of its own, matching the server
# (ClasslessMgr::GateOverpowerOnDodge). Spell.dbc columns: 5 AttributesEx,
# 20 CasterAuraState, 208 SpellFamilyName, 209 the first SpellFamilyFlags word.
SPELL_ATTRIBUTES_EX_COLUMN = 5
SPELL_CASTER_AURA_STATE_COLUMN = 20
SPELL_FAMILY_NAME_COLUMN = 208
SPELL_FAMILY_FLAGS0_COLUMN = 209
SPELLFAMILY_WARRIOR = 4
OVERPOWER_FAMILY_FLAG = 0x00000004
SPELL_ATTR1_FINISHING_MOVE_DAMAGE = 0x00100000
OVERPOWER_AURA_STATE = 21   # never used by any spell or by the core


def gate_overpower_on_dodge(data: bytes, class_spells):
    """Take Overpower off combo points in the client's Spell.dbc.

    The stock "only useable after the target dodges" is a combo point: the
    server hands a warrior one on the dodge, Overpower is flagged a finishing
    move, and the client lights the button when there is a point on the target.
    A Hero with a rogue builder shares that one pool, so Sinister Strike lit
    Overpower and Overpower spent the rogue's points. The server now opens
    Overpower with aura state 21 on a dodge instead and has cleared the
    finishing-move flag; the client needs both changes too, or it keeps asking
    for a combo point the server no longer gives and never lights the button.

    Every row in `class_spells` with the warrior family and Overpower's class
    bit: the stock ranks and, once the generated rows are filed under their
    base's tab, the elemental variants.

    Returns (new_dbc_bytes, rows_changed).
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != SPELL_FIELDS or record_size != SPELL_FIELDS * 4:
        raise DbcError(
            "Spell.dbc has %d fields of %d bytes, expected %d of %d. "
            "This client build is not the 3.3.5a layout this patch understands."
            % (field_count, record_size, SPELL_FIELDS, SPELL_FIELDS * 4))

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])

    def col(base, column):
        return base + column * 4

    changed = 0
    for index in range(record_count):
        base = index * record_size
        spell_id = struct.unpack_from("<I", records, base)[0]
        if spell_id not in class_spells:
            continue
        family = struct.unpack_from("<I", records, col(base, SPELL_FAMILY_NAME_COLUMN))[0]
        flags0 = struct.unpack_from("<I", records, col(base, SPELL_FAMILY_FLAGS0_COLUMN))[0]
        if family != SPELLFAMILY_WARRIOR or not (flags0 & OVERPOWER_FAMILY_FLAG):
            continue
        attr_ex = struct.unpack_from("<I", records, col(base, SPELL_ATTRIBUTES_EX_COLUMN))[0]
        state = struct.unpack_from("<I", records, col(base, SPELL_CASTER_AURA_STATE_COLUMN))[0]
        new_attr = attr_ex & ~SPELL_ATTR1_FINISHING_MOVE_DAMAGE
        if new_attr == attr_ex and state == OVERPOWER_AURA_STATE:
            continue
        struct.pack_into("<I", records, col(base, SPELL_ATTRIBUTES_EX_COLUMN), new_attr)
        struct.pack_into("<I", records, col(base, SPELL_CASTER_AURA_STATE_COLUMN), OVERPOWER_AURA_STATE)
        changed += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + data[strings_off:], changed


# Spell.dbc column 133 is SpellIconID, a row id in SpellIcon.dbc (ID, path).
SPELL_ICON_COLUMN = 133

# Stock spells whose own icon is wrong for a Hero. Auto Shot's is
# Ability_Whirlwind: a hunter never sees it, because the client paints the
# equipped ranged weapon over it, but a Hero holds Auto Shot from level 1 with a
# sword in hand and the whirlwind is what shows.
SPELL_ICON_OVERRIDES = {
    75: "Interface\\Icons\\INV_Weapon_Bow_05",   # Auto Shot
    21391: "Interface\\Icons\\Spell_Shadow_Skull",   # the nemesis mark
    36779: "Interface\\Icons\\Spell_DeathKnight_Vendetta",   # Swear Vendetta
    54060: "Interface\\Icons\\Spell_Nature_BloodLust",   # nemesis trait: Bloodlust
    70522: "Interface\\Icons\\Ability_Warrior_ShieldWall",   # nemesis trait: Ironhide
    6747: "Interface\\Icons\\Spell_Shadow_AntiMagicShell",   # nemesis trait: Spellward
    6748: "Interface\\Icons\\Ability_Creature_Poison_03",   # nemesis trait: Venomous
    15068: "Interface\\Icons\\Spell_Shadow_UnholyFrenzy",   # nemesis trait: Unyielding
    23674: "Interface\\Icons\\Ability_Warrior_BattleShout",   # nemesis trait: Warband
    24653: "Interface\\Icons\\Spell_Nature_Rejuvenation",   # nemesis trait: Relentless
    32557: "Interface\\Icons\\Spell_Fire_Fire",   # nemesis trait: Weak to Fire
    36676: "Interface\\Icons\\Spell_Frost_FrostBolt02",   # nemesis trait: Weak to Frost
    45016: "Interface\\Icons\\Spell_Shadow_ShadowBolt",   # nemesis trait: Weak to Shadow
    47929: "Interface\\Icons\\Spell_Nature_Lightning",   # nemesis trait: Weak to Nature
    48031: "Interface\\Icons\\Spell_Arcane_Blast",   # nemesis trait: Weak to Arcane
    48209: "Interface\\Icons\\Spell_Holy_HolyBolt",   # nemesis trait: Weak to Holy
    46334: "Interface\\Icons\\Spell_Frost_Stun",   # nemesis trait: Brittle
    47464: "Interface\\Icons\\Ability_Rogue_Sprint",   # nemesis trait: Cowardly
    33930: "Interface\\Icons\\INV_Misc_QuestionMark",   # nemesis trait: Hidden Weakness
}

# Stock spells the module uses under a name of its own: id -> (name, tooltip).
# 21391 is the nemesis mark (ClasslessMgr::NEMESIS_TRACK_SPELL), stock name
# "Syndicate Tracker (MURP) DND", which every nearby player sees on the
# creature's debuffs. The tooltip is what hovering that debuff shows.
SPELL_RENAMES = {
    21391: ("Nemesis", "This creature killed a Hero and carries their mark."),
    36779: ("Swear Vendetta", "Swear vendetta on a creature at or above your level. It becomes your Sworn nemesis, "
                              "for you alone: a rare elite above your level in a blood fury, waiting where it "
                              "lives. Nemesis runs only, one at a time."),
    # A nemesis's strengths and weakness, shown on its frame to its Hero alone
    # (ClasslessMgr::NEMESIS_STRENGTH_SPELLS, NEMESIS_WEAKNESS_SPELLS,
    # NEMESIS_HIDDEN_WEAKNESS_SPELL): stock test spells nothing casts. The
    # addon puts the realm's numbers into these tooltips.
    54060: ("Bloodlust", "Attacks and casts faster."),
    70522: ("Ironhide", "Takes less physical damage."),
    6747: ("Spellward", "Takes less spell damage."),
    6748: ("Venomous", "Its hits poison you."),
    15068: ("Unyielding", "Deals more damage when badly hurt."),
    23674: ("Warband", "Calls its kind to its side, once a fight."),
    24653: ("Relentless", "Regains health quickly out of combat."),
    32557: ("Weak to Fire", "Takes more damage from Fire."),
    36676: ("Weak to Frost", "Takes more damage from Frost."),
    45016: ("Weak to Shadow", "Takes more damage from Shadow."),
    47929: ("Weak to Nature", "Takes more damage from Nature."),
    48031: ("Weak to Arcane", "Takes more damage from Arcane."),
    48209: ("Weak to Holy", "Takes more damage from Holy."),
    46334: ("Brittle", "A stun ends its rage and leaves it open."),
    47464: ("Cowardly", "Flees when badly hurt, and takes more damage after."),
    33930: ("Hidden Weakness", "It has a weakness. Find it in the fight."),
}

# Stock spell columns the module needs set to its own values: id -> {column: value}.
# 36779 is Swear Vendetta (ClasslessMgr::SWEAR_VENDETTA_SPELL), a stock dummy:
# its cooldown drawn (29 RecoveryTime, ms; the server takes the realm's own from
# Nemesis.SwornCooldownMinutes, default 30), Hunter's Mark's look when it lands
# (131 SpellVisual), its second target cleared (89 EffectImplicitTargetB: 38
# looks for a nearby creature by script conditions it has none of), and two
# requirements of the stock row cleared, as the server clears them: a target
# below 20% health (21 TargetAuraState 2, Execute's "You can't do that yet")
# and one area group (225 AreaGroupId 1).
SPELL_FIELD_OVERRIDES = {
    36779: {29: 30 * 60 * 1000, 131: 3239, 89: 0, 21: 0, 225: 0},
}


def set_spell_fields(spell_data: bytes, overrides=None):
    """Write SPELL_FIELD_OVERRIDES into stock rows. Returns (new_dbc_bytes, changed)."""
    overrides = SPELL_FIELD_OVERRIDES if overrides is None else overrides
    record_count, field_count, record_size, string_size = parse_header(spell_data)
    if field_count != SPELL_FIELDS or record_size != SPELL_FIELDS * 4:
        raise DbcError("Spell.dbc is not the 3.3.5a layout this patch understands.")
    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(spell_data[records_off:strings_off])
    changed = 0
    for index in range(record_count):
        base = index * record_size
        fields = overrides.get(struct.unpack_from("<I", records, base)[0])
        if not fields:
            continue
        before = bytes(records[base:base + record_size])
        for col, value in fields.items():
            struct.pack_into("<I", records, base + col * 4, value)
        if bytes(records[base:base + record_size]) != before:
            changed += 1
    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count, record_size, string_size)
    return header + bytes(records) + spell_data[strings_off:], changed
# Spell.dbc's text columns: name, rank, description, tooltip, each 16 locale
# columns then a flags column (the forged and elemental appenders use the same)
SPELL_NAME_COLUMN = 136
SPELL_DESCRIPTION_COLUMN = 170
SPELL_TOOLTIP_COLUMN = 187
SPELL_LOCALES = 16


def rename_spells(spell_data: bytes, renames=None):
    """Give stock spells a name and a buff tooltip of the module's own, in every
    locale column so a client of any locale reads it. A spell that already
    reads that way is left alone, so a second pass changes nothing.
    Returns (new_dbc_bytes, renamed)."""
    renames = SPELL_RENAMES if renames is None else renames
    record_count, field_count, record_size, string_size = parse_header(spell_data)
    if field_count != SPELL_FIELDS or record_size != SPELL_FIELDS * 4:
        raise DbcError("Spell.dbc is not the 3.3.5a layout this patch understands.")
    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(spell_data[records_off:strings_off])
    strings = bytearray(spell_data[strings_off:])

    def add(text):
        off = len(strings)
        strings.extend(text.encode("utf-8") + b"\0")
        return off

    renamed = 0
    for index in range(record_count):
        base = index * record_size
        spell_id = struct.unpack_from("<I", records, base)[0]
        if spell_id not in renames:
            continue
        name, tooltip = renames[spell_id]
        current = read_string(bytes(strings), struct.unpack_from("<I", records, base + SPELL_NAME_COLUMN * 4)[0])
        current_tip = read_string(bytes(strings), struct.unpack_from("<I", records, base + SPELL_TOOLTIP_COLUMN * 4)[0])
        if current == name and current_tip == tooltip:
            continue
        name_off, tip_off = add(name), add(tooltip)
        for col in range(SPELL_LOCALES):
            struct.pack_into("<I", records, base + (SPELL_NAME_COLUMN + col) * 4, name_off)
            struct.pack_into("<I", records, base + (SPELL_DESCRIPTION_COLUMN + col) * 4, tip_off)
            struct.pack_into("<I", records, base + (SPELL_TOOLTIP_COLUMN + col) * 4, tip_off)
        renamed += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count, record_size, len(strings))
    return header + bytes(records) + bytes(strings), renamed


def set_spell_icons(spell_data: bytes, icon_data: bytes, overrides=None):
    """Point stock spells at a different SpellIcon.dbc row.

    `overrides` maps spell id to an icon PATH, resolved against the client's
    own SpellIcon.dbc so no row id is assumed. Returns (new_dbc_bytes, changed).
    """
    overrides = SPELL_ICON_OVERRIDES if overrides is None else overrides

    icon_count, _icon_fields, icon_size, _icon_strings = parse_header(icon_data)
    icon_strings = icon_data[20 + icon_count * icon_size:]
    icon_ids = {}
    for index in range(icon_count):
        icon_id, name_off = struct.unpack_from("<2I", icon_data, 20 + index * icon_size)
        icon_ids[read_string(icon_strings, name_off).lower()] = icon_id
    wanted = {}
    for spell_id, path in overrides.items():
        if path.lower() not in icon_ids:
            raise DbcError("SpellIcon.dbc has no %s for spell %d" % (path, spell_id))
        wanted[spell_id] = icon_ids[path.lower()]

    record_count, field_count, record_size, string_size = parse_header(spell_data)
    if field_count != SPELL_FIELDS or record_size != SPELL_FIELDS * 4:
        raise DbcError("Spell.dbc is not the 3.3.5a layout this patch understands.")
    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(spell_data[records_off:strings_off])

    changed = 0
    for index in range(record_count):
        base = index * record_size
        icon_id = wanted.get(struct.unpack_from("<I", records, base)[0])
        if icon_id is None:
            continue
        if struct.unpack_from("<I", records, base + SPELL_ICON_COLUMN * 4)[0] != icon_id:
            struct.pack_into("<I", records, base + SPELL_ICON_COLUMN * 4, icon_id)
            changed += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + spell_data[strings_off:], changed



# Spell.dbc columns the cost floor needs (3.3.5a layout, 0-based)
SPELL_POWERTYPE_COLUMN = 41
SPELL_MANACOST_COLUMN = 42
SPELL_MANACOSTPCT_COLUMN = 204     # nearly every caster spell prices itself here
SPELL_CATEGORY_COLUMN = 1          # the cooldown group, NOT the GCD group
SPELL_RECOVERY_COLUMN = 29         # the spell's own cooldown, in ms
SPELL_CATEGORYRECOVERY_COLUMN = 30 # the cooldown shared by its category
SPELL_EFFECT_COLUMN = 71          # +1, +2 for the other two effects
SPELL_DIESIDES_COLUMN = 74
SPELL_BASEPOINTS_COLUMN = 80
SPELL_AURA_COLUMN = 95
SPELL_MISCVALUE_COLUMN = 110
SPELL_EFFECTCLASSMASK_COLUMN = 122   # three words per effect, effect-major
SPELL_CLASSSET_COLUMN = 208
SPELL_CLASSMASK_COLUMN = 209

TALENT_FIELDS = 23
TALENT_RANK_COLUMNS = range(4, 13)   # SpellRank[9]

_SPELL_EFFECT_APPLY_AURA = 6
_AURA_ADD_FLAT_MODIFIER = 107
_AURA_ADD_PCT_MODIFIER = 108
_SPELLMOD_COST = 14
_SPELLMOD_COOLDOWN = 11
SPELL_ATTRIBUTESEX6_COLUMN = 10
# SPELL_ATTR6_NO_CATEGORY_COOLDOWN_MODS: the core refuses to apply a
# cooldown modifier to the CATEGORY cooldown of a spell carrying it.
_ATTR6_NO_CATEGORY_COOLDOWN_MODS = 0x80000000
# rage and runic power are stored times ten and shown divided
_POWER_RAGE, _POWER_RUNIC = 1, 6


def _deepest_modifier(records, offset_of, spell_id, want_op):
    """The deepest reduction of `want_op` this spell's own effects carry.

    Returns (family, mask_words, is_flat, value) or None. Shared by the cost and
    cooldown floors: both ask the same question of the same rows and differ only
    in the SpellModOp they are looking for.
    """
    base = offset_of.get(spell_id)
    if base is None:
        return None

    def col(column):
        return struct.unpack_from("<I", records, base + column * 4)[0]

    family = col(SPELL_CLASSSET_COLUMN)
    best = None
    for eff in range(3):
        if col(SPELL_EFFECT_COLUMN + eff) != _SPELL_EFFECT_APPLY_AURA:
            continue
        aura = col(SPELL_AURA_COLUMN + eff)
        if aura not in (_AURA_ADD_FLAT_MODIFIER, _AURA_ADD_PCT_MODIFIER):
            continue
        if col(SPELL_MISCVALUE_COLUMN + eff) != want_op:
            continue
        value = struct.unpack_from(
            "<i", records, base + (SPELL_BASEPOINTS_COLUMN + eff) * 4)[0]
        if col(SPELL_DIESIDES_COLUMN + eff) == 1:
            value += 1
        if value >= 0:
            continue                      # only reductions lower a floor
        start = SPELL_EFFECTCLASSMASK_COLUMN + 3 * eff
        candidate = (family, (col(start), col(start + 1), col(start + 2)),
                     aura == _AURA_ADD_FLAT_MODIFIER, value)
        if best is None or value < best[3]:
            best = candidate
    return best


GLYPH_SPELL_COLUMN = 1               # GlyphProperties.dbc: Id, SpellId, Flags, IconId


def glyph_spell_ids(glyph_data: bytes):
    """Every spell a glyph applies, from GlyphProperties.dbc.

    A glyph's modifier is an aura like a talent's, but no talent row lists it,
    so the floors never saw it: Glyph of Resonating Power took 5 rage off
    Thunder Clap on the server while the client still refused below the
    Improved Thunder Clap price. Pass these as `extra_modifier_spells`.
    """
    count, fields, size, _strings = parse_header(glyph_data)
    if fields <= GLYPH_SPELL_COLUMN:
        raise DbcError("GlyphProperties.dbc has %d fields, too few for SpellId"
                       % fields)
    out = []
    for index in range(count):
        spell = struct.unpack_from(
            "<I", glyph_data, 20 + index * size + GLYPH_SPELL_COLUMN * 4)[0]
        if spell:
            out.append(spell)
    return out


def lower_talent_reduced_costs(spell_data: bytes, talent_data: bytes,
                               class_spells, stock_costs: bytes = None,
                               extra_modifier_spells=(), pct_families=(), reach=()):
    """Lower each spell's cost to the least any Hero build could pay.

    The client checks power itself before it will send a cast, and it cannot
    apply a talent from another class to that check any more than it can to a
    tooltip: the modifier packet carries a class-mask bit and no spell family,
    so the client only ever matches the chassis's own. With Improved Thunder
    Clap the server wanted 16 rage and the client still refused at 16, saying
    "Not enough rage" without sending anything.

    The server is the authority on what a cast costs, so the fix is to make the
    client's copy permissive: set it to the lowest cost any combination of
    talents could produce. A Hero WITH the talents can then cast at their real
    cost, and one WITHOUT gets the same refusal as before -- from the server
    instead of locally, with the same message.

    The tooltip is not left showing the lowered number: the server sends the
    true cost for every costed spell a Hero owns and the addon writes it in.

    Never raises a cost, and never takes one to zero -- a cost of zero prints
    no cost line at all, and then there is nothing for the addon to correct.

    `stock_costs` is the table to read the ORIGINAL cost from, when spell_data
    has already been through another step. Pass the client's own untouched
    Spell.dbc: read the base from the row being written and a second run would
    reduce the already-reduced number, so running the installer twice would walk
    every cost down to the floor.

    `extra_modifier_spells` names talent spells that Talent.dbc does not list.
    The Hero tree is a world table on the server and never reaches the client's
    Talent.dbc, so the talents that reduce a forged spell's cost -- Thrift is
    the one that does today -- were invisible here: the server charged 70% and
    the client still refused at 100%, which is the Improved Thunder Clap bug
    again with the module's own talents. Pass the deepest rank of each such
    talent; the modifier itself is read out of the spell row like any other.
    Glyph spells (glyph_spell_ids) go here too, for the same reason.

    `pct_families` names the spell families whose PERCENTAGE cost may also be
    lowered. A percentage-priced spell has a ManaCost of zero and was skipped
    outright, so a reduction on one could never reach the client -- but lowering
    it has a price of its own: the tooltip then reads the lowered number for
    anyone WITHOUT the talent, and only a correction from the server puts it
    back. The server sends one for every spell with a flat cost and for none
    priced by percentage, because doing that once overwrote 1474 correct caster
    tooltips with the server's own arithmetic. So this is opt-in and empty by
    default; the installer passes the module's own family, where the correction
    is guaranteed. Only the multiplying modifiers apply here in any case: a flat
    modifier is in power units and there is no base mana in this table to turn it
    into a percentage.

    Returns (new_dbc_bytes, rows_lowered).
    """
    record_count, field_count, record_size, string_size = parse_header(spell_data)
    if field_count != SPELL_FIELDS or record_size != SPELL_FIELDS * 4:
        raise DbcError(
            "Spell.dbc has %d fields of %d bytes, expected %d of %d."
            % (field_count, record_size, SPELL_FIELDS, SPELL_FIELDS * 4))

    stock = spell_data if stock_costs is None else stock_costs
    s_count, _s_fields, s_size, _s_str = parse_header(stock)
    stock_cost_of, stock_pct_of = {}, {}
    for index in range(s_count):
        base = 20 + index * s_size
        stock_pct_of[struct.unpack_from("<I", stock, base)[0]] = \
            struct.unpack_from("<I", stock, base + SPELL_MANACOSTPCT_COLUMN * 4)[0]
        stock_cost_of[struct.unpack_from("<I", stock, base)[0]] =             struct.unpack_from("<I", stock, base + SPELL_MANACOST_COLUMN * 4)[0]

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(spell_data[records_off:strings_off])

    offset_of = {}
    for index in range(record_count):
        base = index * record_size
        offset_of[struct.unpack_from("<I", records, base)[0]] = base

    def col(base, column):
        return struct.unpack_from("<I", records, base + column * 4)[0]

    # ---- what each talent can take off a cost, at its best rank -------------
    t_count, t_fields, t_size, _t_str = parse_header(talent_data)
    if t_fields < max(TALENT_RANK_COLUMNS) + 1:
        raise DbcError("Talent.dbc has %d fields, too few for SpellRank[9]"
                       % t_fields)

    def cost_modifier(spell_id):
        return _deepest_modifier(records, offset_of, spell_id, _SPELLMOD_COST)

    modifiers = []          # (family, mask_words, is_flat, value)
    for index in range(t_count):
        row = struct.unpack_from("<%dI" % t_fields, talent_data,
                                 20 + index * t_size)
        best = None
        for column in TALENT_RANK_COLUMNS:
            candidate = cost_modifier(row[column]) if row[column] else None
            # ranks of one talent do not stack: keep the deepest cut
            if candidate is not None and (best is None or candidate[3] < best[3]):
                best = candidate
        if best is not None:
            modifiers.append(best)

    # and the talents the client's own table has never heard of
    for spell_id in extra_modifier_spells:
        best = cost_modifier(spell_id)
        if best is not None:
            modifiers.append(best)

    # ---- apply every reduction that can reach each spell --------------------
    lowered = 0
    for spell_id, base in offset_of.items():
        if spell_id not in class_spells:
            continue
        cost = stock_cost_of.get(spell_id, col(base, SPELL_MANACOST_COLUMN))
        pct = stock_pct_of.get(spell_id, col(base, SPELL_MANACOSTPCT_COLUMN))
        if not cost and not pct:
            continue
        family = col(base, SPELL_CLASSSET_COLUMN)
        mask = (col(base, SPELL_CLASSMASK_COLUMN),
                col(base, SPELL_CLASSMASK_COLUMN + 1),
                col(base, SPELL_CLASSMASK_COLUMN + 2))

        total_flat, total_mul = 0, 1.0
        for mod_family, mod_mask, is_flat, value in modifiers:
            if mod_family != family:
                continue
            if not any(a & b for a, b in zip(mod_mask, mask)):
                continue
            if is_flat:
                total_flat += value
            else:
                total_mul *= (100.0 + value) / 100.0
        # and the general talents of other classes that reach this spell
        for targets, is_flat, value in reach:
            if spell_id not in targets or value >= 0:
                continue
            if is_flat:
                total_flat += value
            else:
                total_mul *= (100.0 + value) / 100.0
        if not total_flat and total_mul == 1.0:
            continue

        power = col(base, SPELL_POWERTYPE_COLUMN)
        floor = 10 if power in (_POWER_RAGE, _POWER_RUNIC) else 1
        wrote = False

        if cost:
            new_cost = int(cost * total_mul) + total_flat
            if new_cost < floor:
                new_cost = floor
            if new_cost < cost and col(base, SPELL_MANACOST_COLUMN) != new_cost:
                struct.pack_into("<I", records,
                                 base + SPELL_MANACOST_COLUMN * 4, new_cost)
                wrote = True

        # A percentage of base mana. Only the multiplying modifiers belong here;
        # see the note in the docstring about the flat ones, and about why this
        # is limited to the families that are certain to be corrected.
        if pct and total_mul != 1.0 and family in pct_families:
            new_pct = int(pct * total_mul)
            if new_pct < 1:
                new_pct = 1
            if new_pct < pct and col(base, SPELL_MANACOSTPCT_COLUMN) != new_pct:
                struct.pack_into("<I", records,
                                 base + SPELL_MANACOSTPCT_COLUMN * 4, new_pct)
                wrote = True

        if wrote:
            lowered += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + spell_data[strings_off:], lowered


ITEM_FIELDS = 8


def append_items(data: bytes, rows):
    """Add a row per generated item to Item.dbc.

    Item.dbc is how the client draws an item it has never asked the server
    about: GetItemIcon and GetItemInfo read class, subclass, display and slot
    straight out of it. A stock item is in there, so its icon appears at once.
    A custom item is not, so nothing can draw it until an item query comes back
    -- and a bag addon that renders from a saved slot list paints
    INV_Misc_QuestionMark in the meantime. Clearing the client's Cache makes it
    worse: that throws away the only copy the client had.

    Eight int columns, no strings: ID, ClassID, SubclassID,
    SoundOverrideSubclassID, Material, DisplayInfoID, InventoryType,
    SheatheType.

    An id already in the table is skipped rather than duplicated, so re-running
    the installer over its own output changes nothing.

    Returns (new_dbc_bytes, rows_added, rows_skipped).
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if field_count != ITEM_FIELDS or record_size != ITEM_FIELDS * 4:
        raise DbcError(
            "Item.dbc has %d fields of %d bytes, expected %d of %d. "
            "This client build is not the 3.3.5a layout this patch understands."
            % (field_count, record_size, ITEM_FIELDS, ITEM_FIELDS * 4))

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(data[records_off:strings_off])

    have = set()
    for index in range(record_count):
        have.add(struct.unpack_from("<I", records, index * record_size)[0])

    added = skipped = 0
    for row in rows:
        entry = int(row["entry"])
        if entry in have:
            skipped += 1
            continue
        records += struct.pack(
            "<8i", entry, int(row["cls"]), int(row["sub"]), int(row["sound_sub"]),
            int(row["material"]), int(row["display"]), int(row["inv"]),
            int(row["sheathe"]))
        have.add(entry)
        added += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count + added, field_count,
                                      record_size, string_size)
    return header + bytes(records) + data[strings_off:], added, skipped

def class_spell_ids(sla_data: bytes, skill_categories: dict) -> set:
    """Every spell id on a class (category 7) SkillLineAbility row."""
    record_count, field_count, record_size, _string_size = parse_header(sla_data)
    if field_count != SKILLLINEABILITY_FIELDS:
        raise DbcError("SkillLineAbility.dbc has %d fields, expected %d"
                       % (field_count, SKILLLINEABILITY_FIELDS))
    out = set()
    for index in range(record_count):
        base = 20 + index * record_size
        line, spell = struct.unpack_from("<2I", sla_data, base + 1 * 4)
        if skill_categories.get(line) == SKILL_CATEGORY_CLASS:
            out.add(spell)
    return out


def skill_line_categories(data: bytes) -> dict:
    """SkillLine.dbc -> {skill line id: categoryId}. Field 1 is the category."""
    record_count, field_count, record_size, _string_size = parse_header(data)
    out = {}
    for index in range(record_count):
        row_id, category = struct.unpack_from("<2I", data, 20 + index * record_size)
        out[row_id] = category
    return out


def single_class_combos(data: bytes, shell_class: int):
    """Rebuild CharBaseInfo.dbc so every race offers exactly one class.

    The class list is COSMETIC on a classless realm: every Hero runs on the
    same chassis, so offering ten renamed-to-Hero buttons would be ten copies
    of the same non-choice. One row per playable race, all pointing at one
    shell class, keeps every race creatable and removes the question.

    The shell IS the chassis (Paladin, install.py SHELL_CLASS): a Hero is
    created as one directly, with no conversion on the server.

    Returns (new_dbc_bytes, race_count).
    """
    record_count, field_count, record_size, string_size = parse_header(data)
    if record_size != 2:
        raise DbcError("CharBaseInfo.dbc records are %d bytes, expected 2"
                       % record_size)
    if shell_class not in PLAYABLE_CLASSES:
        raise DbcError("shell class %d is not a playable 3.3.5a class"
                       % shell_class)

    records = bytearray()
    for race in PLAYABLE_RACES:
        records += bytes([race, shell_class])

    header = WDBC_MAGIC + struct.pack("<4I", len(PLAYABLE_RACES), field_count,
                                      2, 1)
    return header + bytes(records) + b"\0", len(PLAYABLE_RACES)


def lower_talent_reduced_cooldowns(spell_data: bytes, talent_data: bytes,
                                   class_spells, stock: bytes = None,
                                   extra_modifier_spells=(), reach=()):
    """Lower each cooldown to the least any Hero build could reach.

    The mirror of lower_talent_reduced_costs, and for the same reason. The
    client runs its own cooldown sweep from its own Spell.dbc and will not send
    a cast it believes is still recharging; it cannot apply a talent from
    another class to that sweep any more than it can to a power check, because
    the modifier packet carries a class-mask bit and no spell family. The server
    shortens the cooldown and never says so -- it only sends a cooldown packet
    for SPELL_AURA_MOD_COOLDOWN, and only sends the remaining time at login.

    So a Hero with Shield Mastery has a 40 second Shield Block and a 60 second
    button. Lower the client's copy and the server decides; the addon writes the
    true cooldown onto the tooltip, for builds with the talent and without.

    Both cooldown columns move: a spell can carry its own RecoveryTime, its
    category's, or both, and the core applies SPELLMOD_COOLDOWN to each of them
    (Player::AddSpellAndCategoryCooldowns). Never raises one, never takes one to
    zero -- a zero prints no cooldown line at all, and then there is nothing for
    the addon to correct.

    Returns (new_dbc_bytes, rows_lowered).
    """
    record_count, field_count, record_size, string_size = parse_header(spell_data)
    if field_count != SPELL_FIELDS or record_size != SPELL_FIELDS * 4:
        raise DbcError(
            "Spell.dbc has %d fields of %d bytes, expected %d of %d."
            % (field_count, record_size, SPELL_FIELDS, SPELL_FIELDS * 4))

    base_table = spell_data if stock is None else stock
    s_count, _s_fields, s_size, _s_str = parse_header(base_table)
    stock_of = {}
    for index in range(s_count):
        at = 20 + index * s_size
        stock_of[struct.unpack_from("<I", base_table, at)[0]] = (
            struct.unpack_from("<I", base_table, at + SPELL_RECOVERY_COLUMN * 4)[0],
            struct.unpack_from("<I", base_table,
                               at + SPELL_CATEGORYRECOVERY_COLUMN * 4)[0])

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(spell_data[records_off:strings_off])
    offset_of = {}
    for index in range(record_count):
        at = index * record_size
        offset_of[struct.unpack_from("<I", records, at)[0]] = at

    def col(base, column):
        return struct.unpack_from("<I", records, base + column * 4)[0]

    def modifier_of(spell_id):
        return _deepest_modifier(records, offset_of, spell_id, _SPELLMOD_COOLDOWN)

    t_count, t_fields, t_size, _t_str = parse_header(talent_data)
    modifiers = []
    for index in range(t_count):
        row = struct.unpack_from("<%dI" % t_fields, talent_data, 20 + index * t_size)
        best = None
        for column in TALENT_RANK_COLUMNS:
            candidate = modifier_of(row[column]) if row[column] else None
            if candidate is not None and (best is None or candidate[3] < best[3]):
                best = candidate
        if best is not None:
            modifiers.append(best)
    for spell_id in extra_modifier_spells:
        best = modifier_of(spell_id)
        if best is not None:
            modifiers.append(best)

    lowered = 0
    for spell_id, base in offset_of.items():
        if spell_id not in class_spells:
            continue
        rec, catrec = stock_of.get(
            spell_id, (col(base, SPELL_RECOVERY_COLUMN),
                       col(base, SPELL_CATEGORYRECOVERY_COLUMN)))
        if not rec and not catrec:
            continue
        family = col(base, SPELL_CLASSSET_COLUMN)
        mask = (col(base, SPELL_CLASSMASK_COLUMN),
                col(base, SPELL_CLASSMASK_COLUMN + 1),
                col(base, SPELL_CLASSMASK_COLUMN + 2))

        total_flat, total_mul = 0, 1.0
        for mod_family, mod_mask, is_flat, value in modifiers:
            if mod_family != family:
                continue
            if not any(a & b for a, b in zip(mod_mask, mask)):
                continue
            if is_flat:
                total_flat += value
            else:
                total_mul *= (100.0 + value) / 100.0
        # and the general talents of other classes that reach this spell
        for targets, is_flat, value in reach:
            if spell_id not in targets or value >= 0:
                continue
            if is_flat:
                total_flat += value
            else:
                total_mul *= (100.0 + value) / 100.0
        if not total_flat and total_mul == 1.0:
            continue

        # The core skips the category column for a spell that says so, and the
        # two copies have to agree or the client lets a cast through that the
        # server then refuses. One spell in the game carries it today.
        no_category_mods = bool(col(base, SPELL_ATTRIBUTESEX6_COLUMN)
                                & _ATTR6_NO_CATEGORY_COOLDOWN_MODS)

        wrote = False
        for column, current in ((SPELL_RECOVERY_COLUMN, rec),
                                (SPELL_CATEGORYRECOVERY_COLUMN, catrec)):
            if not current:
                continue
            if column == SPELL_CATEGORYRECOVERY_COLUMN and no_category_mods:
                continue
            fresh = int(current * total_mul) + total_flat
            if fresh < 1:
                fresh = 1
            if fresh < current and col(base, column) != fresh:
                struct.pack_into("<I", records, base + column * 4, fresh)
                wrote = True
        if wrote:
            lowered += 1

    header = WDBC_MAGIC + struct.pack("<4I", record_count, field_count,
                                      record_size, string_size)
    return header + bytes(records) + spell_data[strings_off:], lowered


# Categories start at 5000 to clear Blizzard's, which end at 1253. The id is
# carried in a uint16 on both sides, so it must stay under 65535.
SPLIT_CATEGORY_BASE = 5000
SPELLCATEGORY_FIELDS = 2


def split_cross_class_categories(spell_data: bytes, category_data: bytes,
                                 class_spells):
    """Give each spell family its own copy of a shared cooldown category.

    A cooldown category groups spells that share one cooldown. The server only
    ever applies that to spells of the SAME spell family (Player.cpp,
    AddSpellAndCategoryCooldowns: "Only within the same spellfamily"), so for a
    Hero holding Mongoose Bite and Overpower the server keeps them apart. The
    client does not: it greys every spell in the category and then refuses to
    send the cast, so the two disagree and the client wins.

    Splitting the category per family on the CLIENT makes its grouping identical
    to the server's. Same-class sharing is untouched -- Overpower and Revenge
    still share, because they are both warrior.

    The family with the most spells in a category keeps the original id, so the
    fewest rows move. Spells with no family stay put: the server's family test
    separates them from every class already.

    Returns (spell_bytes, category_bytes, spells_moved, categories_added).
    """
    record_count, field_count, record_size, string_size = parse_header(spell_data)
    if field_count != SPELL_FIELDS or record_size != SPELL_FIELDS * 4:
        raise DbcError("Spell.dbc has %d fields of %d bytes, expected %d of %d."
                       % (field_count, record_size, SPELL_FIELDS, SPELL_FIELDS * 4))
    c_count, c_fields, c_size, c_strings = parse_header(category_data)
    if c_fields != SPELLCATEGORY_FIELDS:
        raise DbcError("SpellCategory.dbc has %d fields, expected %d"
                       % (c_fields, SPELLCATEGORY_FIELDS))

    records_off = 20
    strings_off = records_off + record_count * record_size
    records = bytearray(spell_data[records_off:strings_off])

    def col(base, column):
        return struct.unpack_from("<I", records, base + column * 4)[0]

    # who is in which category, by family
    members = {}                       # category -> family -> [record offset]
    for index in range(record_count):
        base = index * record_size
        spell_id = col(base, 0)
        if spell_id not in class_spells:
            continue
        category = col(base, SPELL_CATEGORY_COLUMN)
        family = col(base, SPELL_CLASSSET_COLUMN)
        # A category with no shared cooldown behind it groups nothing.
        if not category or not family:
            continue
        if not col(base, SPELL_CATEGORYRECOVERY_COLUMN):
            continue
        members.setdefault(category, {}).setdefault(family, []).append(base)

    c_records = bytearray(category_data[20:20 + c_count * c_size])
    flags_of, taken = {}, set()
    for index in range(c_count):
        at = index * c_size
        cid = struct.unpack_from("<I", c_records, at)[0]
        flags_of[cid] = struct.unpack_from("<I", c_records, at + 4)[0]
        taken.add(cid)

    next_id = SPLIT_CATEGORY_BASE
    moved, added = 0, 0
    # sorted, so a reinstall produces the same ids as the install before it
    for category in sorted(members):
        families = members[category]
        if len(families) < 2:
            continue
        # the biggest family keeps the original id; ties break on the lower
        # family number so the choice does not wander between runs
        keeps = sorted(families, key=lambda f: (-len(families[f]), f))[0]
        for family in sorted(families):
            if family == keeps:
                continue
            while next_id in taken:
                next_id += 1
            fresh = next_id
            taken.add(fresh)
            next_id += 1
            for base in families[family]:
                struct.pack_into("<I", records, base + SPELL_CATEGORY_COLUMN * 4,
                                 fresh)
                moved += 1
            c_records += struct.pack("<II", fresh, flags_of.get(category, 0))
            added += 1

    spell_out = (WDBC_MAGIC
                 + struct.pack("<4I", record_count, field_count, record_size,
                               string_size)
                 + bytes(records) + spell_data[strings_off:])
    category_out = (WDBC_MAGIC
                    + struct.pack("<4I", c_count + added, c_fields, c_size,
                                  c_strings)
                    + bytes(c_records) + category_data[20 + c_count * c_size:])
    return spell_out, category_out, moved, added
