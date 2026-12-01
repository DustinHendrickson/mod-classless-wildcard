#!/usr/bin/env python3
"""Exercise the whole client-patch pipeline against a real client, read-only.

    python3 selftest.py "B:/World.of.Warcraft.3.3.5a" [--macapp ".../World of Warcraft.app"]
                        [--nro ".../WoW.nro" [--elf ".../Wow.elf"]]

Resolves every source file through the client's archive stack, applies each
transform, builds the archives in a temp folder, reads them back, and checks the
results. Nothing in the client is written to. Exits non-zero on any failure.

The arm64 clients' patch (arm64_patch.json) is checked every run against
exepatch; --macapp and --nro name stock builds (the Mac app, the Switch NRO with
the Wow.elf beside it) to apply and revert it on, in memory. They are never
written to.
"""

from __future__ import annotations

import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib import (blp, charcreate, clientfs, dbc, dkfaces, elemental, exepatch,  # noqa: E402
                 gluestrings, armpatch, lowranks, mpq, outfit)

CHRCLASSES = "DBFilesClient\\ChrClasses.dbc"
CHARBASEINFO = "DBFilesClient\\CharBaseInfo.dbc"
SKILLRACECLASSINFO = "DBFilesClient\\SkillRaceClassInfo.dbc"
SKILLLINEABILITY = "DBFilesClient\\SkillLineAbility.dbc"
SKILLLINE = "DBFilesClient\\SkillLine.dbc"
TALENTTAB = "DBFilesClient\\TalentTab.dbc"
TALENT = "DBFilesClient\\Talent.dbc"
ITEM = "DBFilesClient\\Item.dbc"
SPELL = elemental.SPELL
CHARSTARTOUTFIT = "DBFilesClient\\CharStartOutfit.dbc"
CHARSECTIONS = "DBFilesClient\\CharSections.dbc"
GLUESTRINGS = "Interface\\GlueXML\\GlueStrings.lua"
CHARCREATE_LUA = "Interface\\GlueXML\\CharacterCreate.lua"

FAILURES = []


def check(label, condition, detail=""):
    status = "ok  " if condition else "FAIL"
    print("  [%s] %s%s" % (status, label, (" -- " + detail) if detail else ""))
    if not condition:
        FAILURES.append(label)
    return condition


def installer_payload_names(files):
    """Every file build_data_patch actually writes, by name."""
    import install as installer
    return set(installer.build_data_patch(files, "Hero", [], theme=True))


def dbc_strings(data):
    record_count, _fields, record_size, string_size = dbc.parse_header(data)
    start = 20 + record_count * record_size
    return data[start:start + string_size]


def check_repack_exe(exe):
    """A repack's own Wow.exe (Project Reforged's St0ny build): the signature
    check bypassed its own way and the Face arrow region different, everything
    else at the stock offsets. Built from a stock copy of this client's exe, in
    a temp folder; the client is never written to."""
    print("\n== a repack's Wow.exe")
    with tempfile.TemporaryDirectory() as tmp:
        stock = os.path.join(tmp, "Wow.exe")
        with open(exe, "rb") as handle:
            data = handle.read()
        with open(stock, "wb") as handle:
            handle.write(data)
        exepatch.restore(stock)          # no backup beside it: reverts in place
        with open(stock, "rb") as handle:
            data = bytearray(handle.read())
        check("a stock copy of this exe could be made",
              exepatch.inspect(stock)[0] == exepatch.UNPATCHED)

        # neither the signature patterns nor their patched form survive, and
        # one Face arrow part differs
        for search, _replace, core in exepatch._PATCHES:
            if core:
                at = data.find(exepatch._bytes(search))
                if at >= 0:
                    data[at] ^= 0xFF
        face_offset = exepatch.FACE_ARROW[3][0]
        data[face_offset] ^= 0xFF
        repack = bytes(data)
        path = os.path.join(tmp, "Repack.exe")
        with open(path, "wb") as handle:
            handle.write(repack)

        check("the repack exe cannot take the looks' face fixes",
              not exepatch.looks_supported(path, will_patch=True))
        try:
            summary = exepatch.apply(path, looks=False)
        except RuntimeError as error:
            summary = None
            check("a repack exe still takes the Hero changes", False, str(error))
        if summary is not None:
            with open(path, "rb") as handle:
                patched = handle.read()
            groups = {name: exepatch._group_state(patched, group) for name, group in
                      (("class gates", exepatch.CLASS_GATES), ("totem tool", exepatch.TOTEM_TOOL),
                       ("Hero color", exepatch.HERO_COLOR))}
            check("a repack exe still takes the Hero changes",
                  all(st == "done" for st in groups.values())
                  and patched.count(exepatch._bytes(exepatch.RUNE_REPLACE)) == 1,
                  "%s; %s" % (groups, summary))
            check("but not the eye glow, and its own signature check is kept",
                  patched.count(exepatch._bytes(exepatch.GLOW_SEARCH)) == 1
                  and all(patched.count(exepatch._bytes(replace)) == 0
                          for _s, replace, core in exepatch._PATCHES if core))
            allowed = set()
            for pattern in (exepatch.RUNE_SEARCH,):
                at = repack.find(exepatch._bytes(pattern))
                allowed.update(range(at, at + len(exepatch._bytes(pattern))))
            for group in (exepatch.TOTEM_TOOL, exepatch.CLASS_GATES, exepatch.HERO_COLOR):
                for offset, search, _replace in group:
                    allowed.update(range(offset, offset + len(exepatch._bytes(search))))
            stray = [i for i in range(len(repack)) if repack[i] != patched[i] and i not in allowed]
            check("only the Hero change sites changed on it", len(patched) == len(repack) and not stray,
                  "%d byte(s) outside a known site" % len(stray))
            check("a second run leaves it alone", "left alone" in exepatch.apply(path, looks=False))

        # the eye glow, put on by hand or by an older install, comes back off
        glow_old = exepatch._bytes(exepatch.GLOW_SEARCH)
        glowed = bytearray(repack)
        at = glowed.find(glow_old)
        glowed[at:at + len(glow_old)] = exepatch._bytes(exepatch.GLOW_REPLACE)
        with open(path, "wb") as handle:
            handle.write(bytes(glowed))
        exepatch.apply(path, looks=False)
        with open(path, "rb") as handle:
            unglowed = handle.read()
        check("an eye glow fix with no face edits beside it is taken out",
              unglowed.count(glow_old) == 1)

        # a program none of it fits is refused untouched
        alien = os.path.join(tmp, "Other.exe")
        with open(alien, "wb") as handle:
            handle.write(bytes(len(repack)))
        try:
            exepatch.apply(alien, looks=False)
            refused = False
        except RuntimeError:
            refused = True
        with open(alien, "rb") as handle:
            untouched = handle.read() == bytes(len(repack))
        check("a program none of the patch fits is refused and left as it was",
              refused and untouched and not os.path.exists(exepatch.backup_path(alien)))


def check_arm64_patch(builds):
    """arm64_patch.json: the Wow.exe patch's twin for each Mac and Switch
    build. Every byte patch needs a twin in every build, the shared constants
    must agree, and with a build at hand the table must apply and revert to the
    byte and be exactly what gen_arm64_patch.py writes from it. `builds` is
    [(program path, elf path or None)]."""
    print("\n== arm64 clients (arm64_patch.json)")
    manifest = armpatch.load_manifest()
    entries = manifest.get("builds", [])
    check("arm64_patch.json holds a Mac and a Switch build",
          {b.get("platform") for b in entries} >= {"mac", "switch"},
          ", ".join(sorted("%s %s" % (b.get("platform"), b.get("key", "")[:8]) for b in entries)))
    wanted = {("INTERFACE",), ("GLOW",), ("RUNE",), ("FACE_ARROW",), ("TOTEM_TOOL",),
              ("HERO_COLOR",)} | {("CLASS_GATES", i) for i in range(len(exepatch.CLASS_GATES))}
    # movz w10, #FILL_FIRST_ID: the Face arrow caves compare row ids with it
    fill = (0x52800000 | (exepatch.FILL_FIRST_ID << 5) | 10).to_bytes(4, "little").hex().upper()
    for build in entries:
        label = "%s %s" % (build["platform"], build["key"][:8])
        twins = {tuple(g["twin"]) for g in build["groups"]}
        check("%s: every Wow.exe patch has a twin" % label, twins == wanted,
              "missing %s, unknown %s" % (sorted(wanted - twins), sorted(twins - wanted)))
        spans, bad = [], []
        for group in build["groups"]:
            if not group["parts"] and not group.get("built"):
                bad.append(group["name"])
            for off, stock, patched in group["parts"]:
                if len(stock) != len(patched) or stock == patched or len(stock) % 2:
                    bad.append(group["name"])
                spans.append((off, off + len(stock) // 2))
        spans.sort()
        overlap = [a for a, b in zip(spans, spans[1:]) if a[1] > b[0]]
        check("%s: every part changes its bytes, and no two overlap" % label,
              not bad and not overlap, "%s %s" % (bad, overlap))
        color = [g for g in build["groups"] if g["name"] == "class-color"]
        check("%s: the nameplate color is exepatch's Hero color" % label,
              color and color[0]["parts"][0][2] == exepatch.HERO_COLOR[0][2].replace(" ", ""))
        faces = [g for g in build["groups"] if g["name"] == "face-arrow"]
        check("%s: the Face arrow caves use the filled faces' first id" % label,
              faces and sum(p[2].count(fill) for p in faces[0]["parts"]) == 2
              and exepatch.FILL_FIRST_ID == dbc.CHARSECTIONS_FILL_FIRST_ID)

    # A player's installer puts edits and caves together without keystone:
    # its instruction table must cover every instruction, and agree with
    # keystone, branches included, wherever keystone is installed.
    import re
    import gen_arm64_patch
    encodings = manifest.get("encodings", {})
    missing = sorted(gen_arm64_patch.template_instructions() - set(encodings))
    check("the instruction table covers every edit and cave", not missing, ", ".join(missing))
    try:
        reference = gen_arm64_patch.keystone_encodings()
    except ImportError:
        print("  [skip] keystone-engine is not installed: the table was not compared with it")
    else:
        import keystone
        ks = keystone.Ks(keystone.KS_ARCH_ARM64, keystone.KS_MODE_LITTLE_ENDIAN)
        texts = list(gen_arm64_patch.CAVES.values()) + [
            part.edit[2] for _n, _t, forms in gen_arm64_patch.SITES for form in forms
            for part in form if isinstance(part, gen_arm64_patch.Code)]
        at = 0x100400000
        differ = []
        for text in texts:
            text = re.sub(r"\{[^}]+\}", "0x%x" % (at + 0x80), text)
            try:
                ours = gen_arm64_patch.assemble(text, at, encodings)
            except gen_arm64_patch.GenError:
                ours = None
            theirs = bytes(ks.asm(text, at)[0])
            if ours != theirs:
                differ.append(text.strip().splitlines()[0][:40])
        check("the table is keystone's, and the built-in assembler matches it",
              reference == encodings and not differ, "; ".join(differ))

    if not builds:
        print("  [skip] no --macapp or --nro build given: the table was not applied to one")
        return
    for path, elf_path in builds:
        exe = armpatch.app_executable(path) if os.path.isdir(path) else path
        data = open(exe, "rb").read()
        build, state = armpatch.identify(data)
        name = os.path.basename(path.rstrip("/\\"))
        check("%s is a build arm64_patch.json knows" % name, build is not None, state or "unknown")
        if not build:
            continue
        stock, _b = armpatch.patched_bytes(data, patched=False)
        patched, _b = armpatch.patched_bytes(data, patched=True)
        check("%s: the stock build is the one the table was written from" % name,
              armpatch.sha256(stock) == build["sha256"] and len(stock) == build["size"])
        check("%s: patched, it reads as patched" % name, armpatch.identify(patched)[1] == "done")
        allowed = set()
        for group in build["groups"]:
            for off, part, _p in group["parts"]:
                allowed.update(range(off, off + len(part) // 2))
        changed = {i for i in range(len(stock)) if stock[i] != patched[i]}
        check("%s: only the listed bytes change" % name, changed and changed <= allowed,
              "%d changed, %d outside" % (len(changed), len(changed - allowed)))
        try:
            reverted = armpatch.patched_bytes(patched, patched=False)[0]
        except RuntimeError as error:
            reverted = str(error)
        check("%s: reverting gives back the stock build" % name, reverted == stock,
              reverted if isinstance(reverted, str) else "")
        try:
            import gen_arm64_patch
            if build["platform"] == "switch" and not elf_path:
                folder = os.path.dirname(os.path.abspath(exe))
                elf_path = next((os.path.join(folder, n) for n in os.listdir(folder)
                                 if n.lower() == "wow.elf"), None)
            with tempfile.TemporaryDirectory() as tmp:
                copy = os.path.join(tmp, "WoW.nro" if build["platform"] == "switch" else "World of Warcraft")
                with open(copy, "wb") as handle:
                    handle.write(stock)
                fresh = gen_arm64_patch.generate(gen_arm64_patch.load(copy, elf_path))
            fresh["label"] = build["label"]
            check("%s: arm64_patch.json is what gen_arm64_patch.py writes from it" % name, fresh == build)
        except ImportError as error:
            print("  [skip] gen_arm64_patch.py needs capstone and keystone-engine (%s)" % error)


def main(argv):
    options = {}
    for flag in ("--macapp", "--nro", "--elf"):
        if flag in argv:
            at = argv.index(flag)
            options[flag] = argv[at + 1] if at + 1 < len(argv) else None
            argv = argv[:at] + argv[at + 2:]
    arm64_builds = ([(options["--macapp"], None)] if options.get("--macapp") else []) + \
        ([(options["--nro"], options.get("--elf"))] if options.get("--nro") else [])
    if len(argv) != 2:
        print(__doc__)
        return 2
    wow = argv[1]
    data_dir = os.path.join(wow, "Data")
    if not os.path.isdir(data_dir):
        print("no Data folder in %s" % wow)
        return 2

    locales = clientfs.detect_locales(data_dir)
    print("client : %s" % wow)
    print("locales: %s" % ", ".join(locales))

    # Test the PRISTINE client, the way the installer reads it. Once the patch
    # has been installed our own archives sit at the top of the chain, and
    # without this every check would be reading its own output back as input --
    # "clear the relic bit" finds nothing to clear and reports 0 instead of 4.
    # Ownership is decided the way uninstall decides it: an archive is ours
    # only if every file in it is one the installer writes.
    import glob
    from install import _is_our_archive
    own = set()
    candidates = glob.glob(os.path.join(data_dir, "patch-*.MPQ"))
    for locale in locales:
        candidates += glob.glob(os.path.join(data_dir, locale, "patch-*.MPQ"))
    for path in candidates:
        if _is_our_archive(path):
            own.add(os.path.basename(path).lower())
    if own:
        print("excluding our own archives from the source chain: %s"
              % ", ".join(sorted(own)))

    for locale in locales:
        print("\n== %s" % locale)
        with clientfs.ClientFiles(data_dir, locale, exclude=own) as files:
            print("  archive chain: %d archives, top is %s"
                  % (len(files.chain), os.path.basename(files.chain[0])))

            # --- ChrClasses -------------------------------------------------
            raw, source = files.find(CHRCLASSES)
            patched, renamed = dbc.rename_all_classes(raw, "Hero")
            patched, unrelic = dbc.clear_relic_slot(patched)
            check("ChrClasses resolved", bool(raw), os.path.basename(source))
            check("all classes renamed", len(renamed) >= 10,
                  "%d records" % len(renamed))

            # Slot 17 is a relic slot for Paladin, DK, Shaman and Druid, and the
            # client draws nothing there -- which made every bow, gun and wand
            # invisible on the Paladin chassis.
            relic_ids = {c[0] for c in unrelic}
            check("relic slot cleared on exactly the 4 relic classes",
                  relic_ids == {2, 6, 7, 11},
                  "classes %s" % sorted(relic_ids))
            still = []
            rcount, rfields, rsize, _rs = dbc.parse_header(patched)
            for index in range(rcount):
                row = struct.unpack_from("<%dI" % rfields, patched, 20 + index * rsize)
                if row[dbc.CHRCLASSES_FLAGS_FIELD] & dbc.CHRCLASSES_FLAG_RELIC_SLOT:
                    still.append(row[0])
            check("no class still has a relic slot", not still, "%s" % still)

            count, fields, size, _ = dbc.parse_header(patched)
            strings = dbc_strings(patched)
            names, tokens = set(), []
            for index in range(count):
                row = struct.unpack_from("<%dI" % fields, patched, 20 + index * size)
                names.add(dbc.read_string(strings, row[dbc.CHRCLASSES_NAME_COLUMNS[0]]))
                tokens.append(dbc.read_string(strings, row[dbc.CHRCLASSES_TOKEN_FIELD]))
            check("every name is Hero", names == {"Hero"}, repr(sorted(names)))
            check("class tokens preserved",
                  {"WARRIOR", "MAGE", "DRUID", "DEATHKNIGHT"} <= set(tokens),
                  ", ".join(tokens[:4]) + ", ...")

            # --- CharBaseInfo -----------------------------------------------
            raw, source = files.find(CHARBASEINFO)
            combos, races = dbc.single_class_combos(raw, 2)  # Paladin shell
            body = combos[20:20 + races * 2]
            pairs = {(body[i], body[i + 1]) for i in range(0, len(body), 2)}
            check("one class per race", len(pairs) == races == 10,
                  "%d rows" % races)
            check("only the Paladin shell is offered",
                  {klass for _race, klass in pairs} == {2})

            # --- CharSections -----------------------------------------------
            # The flag rule below is Wow.exe 0x4f39a0, the one gate every
            # creation and barbershop lookup goes through. Model it here and
            # prove the opened rows pass it for a Paladin AND still pass it for
            # a Death Knight, on both screens.
            def shown(flags, barber, death_knight):
                if not flags & (0x3 if barber else 0x1):
                    return False
                if flags & 0x8:
                    return False
                if death_knight:
                    return bool(flags & 0x14)
                return not flags & 0x4

            raw, source = files.find(CHARSECTIONS)
            looks, opened_looks = dbc.open_death_knight_appearance(raw)
            check("CharSections resolved", bool(raw), os.path.basename(source))
            # The Death Knight looks lean on the eye glow fix reading 0x14 on
            # the face row. Blizzard's faces never carry 0x10; a repack's can
            # (Project Reforged's read 0x11), and that table must be refused.
            check("this client's faces leave 0x10 free, so the looks may be edited",
                  dbc.faces_are_stock(raw))
            doctored = bytearray(raw)
            cs_n, _cs_f, cs_rs, _cs_s = dbc.parse_header(raw)
            face_row = next(i for i in range(cs_n)
                            if struct.unpack_from("<I", raw, 20 + i * cs_rs + 12)[0] == dbc.CHARSECTION_FACE)
            flags_at = 20 + face_row * cs_rs + dbc.CHARSECTIONS_FLAGS_FIELD * 4
            struct.pack_into("<I", doctored, flags_at,
                             struct.unpack_from("<I", raw, flags_at)[0] | dbc.CHARSECTION_DEATH_KNIGHT_TOO)
            check("a table whose faces already carry 0x10 is refused",
                  not dbc.faces_are_stock(bytes(doctored)))
            import install as installer
            unlooked = installer.build_data_patch(files, "Hero", [], theme=True, looks=False)
            check("a program without the face fixes leaves CharSections out of the patch",
                  CHARSECTIONS not in unlooked and CHARSECTIONS in installer_payload_names(files))
            cs_count, cs_fields, cs_size, _cs = dbc.parse_header(raw)
            before = [struct.unpack_from("<10I", raw, 20 + i * cs_size)
                      for i in range(cs_count)]
            after = [struct.unpack_from("<10I", looks, 20 + i * cs_size)
                     for i in range(cs_count)]
            dk_rows = [i for i, r in enumerate(before) if r[7] & 0x4]
            # every race has the three skin colours except Undead, who get faces
            dk_skin_races = {(r[1], r[2]) for r in before
                             if r[7] & 0x4 and r[3] == 0}
            check("Death Knight rows found, three skins per race except Undead",
                  len(dk_rows) > 0 and len(dk_skin_races) == 18
                  and not {race for race, _sex in dk_skin_races} & {5},
                  "%d rows, skins on %d race/sex pairs"
                  % (len(dk_rows), len(dk_skin_races)))
            check("every Death Knight row changed, nothing else",
                  len(opened_looks) == len(dk_rows)
                  and all(before[i] == after[i] for i in range(cs_count)
                          if i not in set(dk_rows))
                  and all(before[i][:7] == after[i][:7]
                          and before[i][8:] == after[i][8:] for i in dk_rows),
                  "%d of %d" % (len(opened_looks), len(dk_rows)))
            lost = []
            for i in range(cs_count):
                for barber in (False, True):
                    if shown(before[i][7], barber, True) and \
                            not shown(after[i][7], barber, True):
                        lost.append(before[i][0])
                    if shown(before[i][7], barber, False) and \
                            not shown(after[i][7], barber, False):
                        lost.append(before[i][0])
            gained = [i for i in dk_rows
                      if shown(before[i][7], False, True)
                      and not shown(after[i][7], False, False)]
            check("Death Knight looks now show for a Paladin at creation",
                  not gained, "%d rows still hidden" % len(gained))
            check("no row lost by anyone, Death Knights included",
                  not lost, "%s" % lost[:5])
            check("re-running the open changes nothing",
                  dbc.open_death_knight_appearance(looks)[1] == [])
            # The skin arrow, Wow.exe 0x4eb150: colour c is offered only when
            # the skin row, the CURRENT FACE's row and the underwear row at c
            # all pass the gate. Blizzard drew the Death Knight skins for three
            # faces per race, so from any other face (the glowing-eye ones
            # included) the arrow skipped them. Model the arrow, show the gap
            # on the opened-only table, and show the fill closes it.
            def skins_offered(table_bytes, race, sex, face):
                count, _f, size, _s = dbc.parse_header(table_bytes)
                index = {}
                for i in range(count):
                    r = struct.unpack_from("<10I", table_bytes, 20 + i * size)
                    if r[1] == race and r[2] == sex:
                        index[(r[3], r[8], r[9])] = r[7]
                colours = {c for (sec, v, c) in index if sec == 0 and v == 0}
                return {c for c in colours
                        if all((sec, v, c) in index
                               and shown(index[(sec, v, c)], False, False)
                               for sec, v in ((0, 0), (1, face), (4, 0)))}

            filled, skin_faces = dbc.fill_death_knight_skin_faces(raw)
            full, _opened = dbc.open_death_knight_appearance(filled)
            dk_colours = {}
            stock_faces = {}
            for r in before:
                if r[3] == 0 and r[7] & 0x4:
                    dk_colours.setdefault((r[1], r[2]), set()).add(r[9])
                if r[3] == 1 and r[9] == 0:
                    stock_faces.setdefault((r[1], r[2]), set()).add(r[8])
            blocked_before, blocked_after = [], []
            for (race, sex), colours in sorted(dk_colours.items()):
                for face in sorted(stock_faces[(race, sex)]):
                    if not colours <= skins_offered(looks, race, sex, face):
                        blocked_before.append((race, sex, face))
                    if not colours <= skins_offered(full, race, sex, face):
                        blocked_after.append((race, sex, face))
            check("without the fill, most faces never reach the Death Knight skins",
                  len(blocked_before) > 100, "%d faces blocked" % len(blocked_before))
            check("with the fill, every face reaches every Death Knight skin",
                  not blocked_after, "%d blocked: %s"
                  % (len(blocked_after), blocked_after[:4]))
            fc, _ff, fs, fss = dbc.parse_header(filled)
            copies = [struct.unpack_from("<10I", filled, 20 + i * fs)
                      for i in range(cs_count, fc)]
            by_id = {r[0]: r for r in before}
            drawn_art = {(r[1], r[2], r[9], r[4], r[5], r[6])
                         for r in before if r[3] == 1}
            check("filled faces reuse Blizzard's own art and flags",
                  copies and fss == dbc.parse_header(raw)[3]
                  and all(c[3] == 1 and c[7] & 0x4 for c in copies)
                  and all((c[1], c[2], c[9], c[4], c[5], c[6]) in drawn_art
                          for c in copies)
                  and len({c[0] for c in copies}) == len(copies)
                  and not {c[0] for c in copies} & set(by_id),
                  "%d rows" % len(copies))
            check("filled faces use ids from %d up, clear of Blizzard's"
                  % dbc.CHARSECTIONS_FILL_FIRST_ID,
                  all(c[0] >= dbc.CHARSECTIONS_FILL_FIRST_ID for c in copies)
                  and max(by_id) < dbc.CHARSECTIONS_FILL_FIRST_ID)
            try:
                dbc.fill_death_knight_skin_faces(filled)
                refused = False
            except dbc.DbcError:
                refused = True
            check("filling an already filled table is refused", refused)

            # What the installer actually ships: every normal face painted in
            # each Death Knight tone from this client's own textures, and only
            # the glowing faces borrowing Blizzard's drawn (glowing) art.
            from install import _is_ours
            textures, painted = dkfaces.generate(files, raw)
            borrowed_dbc, borrowed = dbc.fill_death_knight_skin_faces(raw, normal_faces=False)
            painted_dbc, p_added, p_retex = dbc.add_generated_faces(borrowed_dbc, painted)
            shipped, _o = dbc.open_death_knight_appearance(painted_dbc)
            sc, _sf, ssz, _ss = dbc.parse_header(shipped)
            s_strings = dbc_strings(shipped)
            s_rows = [struct.unpack_from("<10I", shipped, 20 + i * ssz) for i in range(sc)]
            s_face = {(r[1], r[2], r[8], r[9]): r for r in s_rows if r[3] == 1}
            normal_faces = {(r[1], r[2], r[8]) for r in before
                            if r[3] == 1 and r[9] == 0 and not r[7] & 0x4}
            glowing_faces = {(r[1], r[2], r[8]) for r in before
                             if r[3] == 1 and r[9] == 0 and r[7] & 0x4}
            missing, glows, wrong_tex = [], [], []
            for race, sex, face in sorted(normal_faces):
                for colour in dk_colours.get((race, sex), ()):
                    row = s_face.get((race, sex, face, colour))
                    if not row:
                        missing.append((race, sex, face, colour))
                        continue
                    if row[7] != dbc.CHARSECTION_PLAYER:
                        glows.append((race, sex, face, colour, hex(row[7])))
                    names = [dbc.read_string(s_strings, row[4]), dbc.read_string(s_strings, row[5])]
                    if not all(n in textures and n.endswith("_dk%d.blp" % colour) for n in names):
                        wrong_tex.append((race, sex, face, colour, names[0]))
            check("every normal face is painted in every Death Knight tone",
                  not missing and painted and p_added + p_retex == len(painted),
                  "%d pairs (%d new rows, %d of Blizzard's repointed), %d missing"
                  % (len(painted), p_added, p_retex, len(missing)))
            check("a painted face never glows (flags exactly 0x01)",
                  not glows, "%s" % glows[:3])
            check("each painted row points at its own painted textures",
                  not wrong_tex, "%s" % wrong_tex[:2])
            check("only the glowing faces borrow Blizzard's drawn art",
                  borrowed and {(b[1], b[2], b[3]) for b in borrowed} <= glowing_faces,
                  "%d borrowed rows" % len(borrowed))
            # the Face arrows offer ids below 30000 and skip the rest, so the
            # painted rows must sit in [20000, 30000) and the borrowed above
            in_painted = [r for r in s_rows if dbc.CHARSECTIONS_GENERATED_FIRST_ID
                          <= r[0] < dbc.CHARSECTIONS_FILL_FIRST_ID]
            in_borrowed = [r for r in s_rows if r[0] >= dbc.CHARSECTIONS_FILL_FIRST_ID]
            check("painted rows sit in the Face arrows' range, borrowed ones above it",
                  len(in_painted) == p_added
                  and all(r[7] == dbc.CHARSECTION_PLAYER for r in in_painted)
                  and len(in_borrowed) == len(borrowed)
                  and all(r[7] & 0x10 for r in in_borrowed),
                  "%d painted, %d borrowed" % (len(in_painted), len(in_borrowed)))
            blocked_shipped = [(race, sex, face) for (race, sex), colours in sorted(dk_colours.items())
                               for face in sorted(stock_faces[(race, sex)])
                               if not colours <= skins_offered(shipped, race, sex, face)]
            check("with painted faces, every face reaches every Death Knight skin",
                  not blocked_shipped, "%d blocked" % len(blocked_shipped))
            bad_blp = []
            for name, data in textures.items():
                src = name.replace("\\cw_", "\\").rsplit("_dk", 1)[0] + ".blp"
                w, h, _px = blp.decode_blp(data)
                sw, sh, _spx = blp.decode_blp(files.find(src)[0])
                if (w, h) != (sw, sh) or data[8:12] != bytes((1, 0, 8, 1)):
                    bad_blp.append(name)
            check("painted textures are palettized BLP2 at their source's size",
                  textures and not bad_blp, "%d textures, %d bad" % (len(textures), len(bad_blp)))
            # The client indexes this table in file order and sizes each list
            # from the last run of rows (dbc.client_index_misses). Rows
            # appended in two blocks once cut Human males to 11 faces and lost
            # every glowing one in game; Blizzard's own table loses none.
            check("the client's index keeps every row of the stock table",
                  not dbc.client_index_misses(raw))
            lost = dbc.client_index_misses(shipped)
            check("the client's index keeps every row of the shipped table",
                  not lost, "%d rows unreachable, first %s" % (len(lost), lost[:2]))
            lost_fb = dbc.client_index_misses(full)
            check("...and of the borrow-everything fallback",
                  not lost_fb, "%d rows unreachable" % len(lost_fb))
            check("uninstall recognises every painted texture as ours",
                  all(_is_ours(n.lower()) for n in textures)
                  and not _is_ours("character\\human\\male\\humanmalefacelower00_00.blp"))
            # Wow.exe's eye glow tests the FACE row; the exe patch widens that
            # test from 0x4 to 0x14. It must light exactly the faces that
            # glowed before: no stock face may already carry 0x10.
            glow_before = {r[0] for r in before if r[3] == 1 and r[7] & 0x4}
            glow_after = {r[0] for r in after if r[3] == 1 and r[7] & 0x14}
            check("eye glow lands on the same faces as before",
                  glow_before and glow_before == glow_after,
                  "%d faces before, %d after" % (len(glow_before), len(glow_after)))
            # --- SkillRaceClassInfo ------------------------------------------
            # The client draws a spellbook tab only for a class skill line its
            # own table allows the character's class. Open them all, as the
            # server SQL already does, and prove none of the targeted lines
            # is still class-locked afterwards.
            raw, source = files.find(SKILLRACECLASSINFO)
            opened_dbc, opened, already = dbc.open_class_skill_lines(raw)
            check("SkillRaceClassInfo resolved", bool(raw), os.path.basename(source))
            rc_, fc_, rs_, _ss = dbc.parse_header(opened_dbc)
            by_skill = {}
            for index in range(rc_):
                row = struct.unpack_from("<8I", opened_dbc, 20 + index * rs_)
                by_skill.setdefault(row[1], []).append(row)
            still_locked = [sk for sk in dbc.CLASS_SKILL_LINES
                            if sk in by_skill
                            and not any(dbc._open_to_all(r) for r in by_skill[sk])]
            # and they must be written the way the CLIENT reads "everyone" --
            # the server's 0/0 wildcard draws no tab
            client_form = [sk for sk in opened
                           if not any((r[3] & dbc.ALL_CLASSES_MASK) == dbc.ALL_CLASSES_MASK
                                      for r in by_skill.get(sk, []))]
            check("opened rows use the client's all-classes mask, not 0/0",
                  not client_form, "%d rows written with a 0 mask" % len(client_form))
            check("class skill lines opened to every class",
                  not still_locked and len(opened) + len(already) > 0,
                  "%d opened, %d already open, %d still locked"
                  % (len(opened), len(already), len(still_locked)))
            # the client list must mirror the server SQL exactly, or the two
            # halves of the fix drift apart silently
            sql_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir,
                                    "data", "sql", "db-world", "cw_world_skillraceclass.sql")
            sql_ids = set()
            try:
                import re as _re
                with open(sql_path, encoding="utf-8") as fh:
                    for m in _re.finditer(r"^\(99\d+,(\d+),", fh.read(), _re.M):
                        sql_ids.add(int(m.group(1)))
            except OSError:
                sql_ids = None
            check("client skill-line list matches the server SQL",
                  sql_ids is None or sql_ids == set(dbc.CLASS_SKILL_LINES),
                  "n/a (SQL not found)" if sql_ids is None else
                  "%d in SQL, %d in client list" % (len(sql_ids), len(dbc.CLASS_SKILL_LINES)))
            # idempotent: patching the patched file adds nothing
            _again, opened_again, _al = dbc.open_class_skill_lines(opened_dbc)
            check("SkillRaceClassInfo patch idempotent", not opened_again,
                  "%d added on second pass" % len(opened_again))

            # --- SkillLineAbility -------------------------------------------
            # The table that really decides spellbook tabs. Prove the model on
            # THIS client: before, a Paladin's tab set is its three spec lines
            # and Eviscerate's line is not among them; after, every class's tab
            # set is every spec line, and nothing outside class lines moved.
            categories = dbc.skill_line_categories(files.find(SKILLLINE)[0])
            raw, source = files.find(SKILLLINEABILITY)
            check("SkillLineAbility resolved", bool(raw), os.path.basename(source))

            def tab_set(blob, class_id):
                rc_, fc_, rs_, _ss = dbc.parse_header(blob)
                bit = 1 << (class_id - 1)
                lines = set()
                for index in range(rc_):
                    row = struct.unpack_from("<%dI" % fc_, blob, 20 + index * rs_)
                    if categories.get(row[1]) == dbc.SKILL_CATEGORY_CLASS and (row[4] & bit):
                        lines.add(row[1])
                return lines

            before_pal = tab_set(raw, 2)
            check("stock Paladin tab set is its own spec lines",
                  {184, 267, 594} <= before_pal and 253 not in before_pal,
                  "%s" % sorted(before_pal))

            sla_dbc, sla_changed, sla_already = dbc.open_class_abilities(raw, categories)
            after_pal = tab_set(sla_dbc, 2)
            check("patched Paladin tab set covers every class line (Assassination, Balance...)",
                  {253, 574, 354, 51, 8} <= after_pal,
                  "%d lines, changed %d rows" % (len(after_pal), sla_changed))

            # nothing outside class lines, and no zero-mask or race-locked row, changed
            rc_, fc_, rs_, _ss = dbc.parse_header(raw)
            untouched_ok = True
            for index in range(rc_):
                o = struct.unpack_from("<%dI" % fc_, raw, 20 + index * rs_)
                n = struct.unpack_from("<%dI" % fc_, sla_dbc, 20 + index * rs_)
                is_target = (categories.get(o[1]) == dbc.SKILL_CATEGORY_CLASS
                             and o[4] and not o[3])
                if is_target:
                    if n[:4] != o[:4] or n[5:] != o[5:]:
                        untouched_ok = False
                elif n != o:
                    untouched_ok = False
            check("only ClassMask on class-line rows changed", untouched_ok)

            _again, changed_again, _al = dbc.open_class_abilities(sla_dbc, categories)
            check("SkillLineAbility patch idempotent", not changed_again,
                  "%d changed on second pass" % changed_again)

            # --- Spell.dbc class tools ---------------------------------------
            # A Hero is handed no class's tools, so a spell that demands one
            # (Stoneskin Totem wants an Earth Totem) can never be cast. The
            # requirement comes off class spells only; profession recipes keep
            # their hammer and their skinning knife.
            class_spells = dbc.class_spell_ids(sla_dbc, categories)
            raw_spell, spell_source = files.find(SPELL)
            spell_dbc, tools_cleared = dbc.clear_spell_tools(raw_spell, class_spells)
            check("Spell.dbc resolved", bool(raw_spell), os.path.basename(spell_source))

            sc, sf, sr, _sss = dbc.parse_header(raw_spell)

            def spell_tools(blob, spell_id):
                for index in range(sc):
                    row = struct.unpack_from("<%dI" % sf, blob, 20 + index * sr)
                    if row[0] == spell_id:
                        return (row[50], row[51], row[222], row[223])
                return None

            before_tools = spell_tools(raw_spell, 8071)
            after_tools = spell_tools(spell_dbc, 8071)
            check("Stoneskin Totem asked for a tool before",
                  before_tools is not None and any(before_tools), "%s" % (before_tools,))
            check("Stoneskin Totem asks for none after",
                  after_tools is not None and not any(after_tools),
                  "%d class spell(s) cleared" % tools_cleared)

            # With the exe patch, a totem keeps its element (the totem bar
            # sorts totems by it) and nothing else: no named item, and no tool
            # but the shaman totems, which are exactly TotemCategory.dbc's
            # type 2 rows (the type exepatch.TOTEM_TOOL reads as carried).
            kept_dbc, _kept_cleared = dbc.clear_spell_tools(raw_spell, class_spells, keep_totem_categories=True)
            kept_tools = spell_tools(kept_dbc, 8071)
            check("with the exe patch, Stoneskin Totem keeps only its Earth Totem category",
                  kept_tools is not None and kept_tools[:2] == (0, 0)
                  and sorted(v for v in kept_tools[2:] if v) == [2], "%s" % (kept_tools,))
            tc_raw = files.find("DBFilesClient\\TotemCategory.dbc")[0]
            tcn, tcf, tcs, _tcss = dbc.parse_header(tc_raw)
            type2 = sorted(struct.unpack_from("<%dI" % tcf, tc_raw, 20 + i * tcs)[0] for i in range(tcn)
                           if struct.unpack_from("<%dI" % tcf, tc_raw, 20 + i * tcs)[tcf - 2] == 2)
            check("the kept categories are exactly the shaman totems (TotemCategory type 2)",
                  type2 == sorted(dbc.SHAMAN_TOTEM_CATEGORIES), "%s / %s" % (type2, dbc.SHAMAN_TOTEM_CATEGORIES))
            stray_tools = 0
            for index in range(sc):
                row_k = struct.unpack_from("<%dI" % sf, kept_dbc, 20 + index * sr)
                if row_k[0] in class_spells and (row_k[50] or row_k[51]
                                                  or any(v and v not in dbc.SHAMAN_TOTEM_CATEGORIES
                                                         for v in (row_k[222], row_k[223]))):
                    stray_tools += 1
            check("no class spell keeps any other tool", not stray_tools, "%d kept one" % stray_tools)
            check("keeping the totem categories is idempotent",
                  not dbc.clear_spell_tools(kept_dbc, class_spells, keep_totem_categories=True)[1])

            # --- stances can be clicked off --------------------------------
            # Exactly the three warrior stances lose the no-cancel flag, they
            # stay stances (0x1), and no other form or field moves.
            import install as installer
            ssf_raw = files.find(installer.SPELLSHAPESHIFTFORM)[0]
            ssf_new, stances = dbc.open_stance_cancel(ssf_raw)
            check("the three warrior stances become cancellable", sorted(stances) == [17, 18, 19],
                  str(stances))
            ffn, fff, ffrs, _ffss = dbc.parse_header(ssf_raw)
            moved = []
            for index in range(ffn):
                old_row = struct.unpack_from("<%dI" % fff, ssf_raw, 20 + index * ffrs)
                new_row = struct.unpack_from("<%dI" % fff, ssf_new, 20 + index * ffrs)
                for col in range(fff):
                    if old_row[col] != new_row[col]:
                        moved.append((old_row[0], col, old_row[col], new_row[col]))
            check("only their flags lose 0x2, and they stay stances",
                  len(moved) == 3 and all(c == dbc.SPELLSHAPESHIFTFORM_FLAGS_FIELD
                                          and o & ~n == dbc.FORM_FLAG_NO_CANCEL and n & dbc.FORM_FLAG_STANCE
                                          for _f, c, o, n in moved), str(moved))
            check("clearing it twice changes nothing", not dbc.open_stance_cancel(ssf_new)[1])

            # Class gates in the interface's own code: each edit lands on this
            # client's file, takes its gate out, and a second pass changes nothing.
            from lib import framexml
            for path, edit, gate in (
                    (framexml.TOTEMFRAME_LUA, framexml.open_totem_frame, "TotemFrame:Hide();"),
                    (framexml.OPTIONS_LUA, lambda s: framexml.open_combo_option(s, 2), 'class ~= "ROGUE"'),
                    (framexml.OPTIONS_XML, lambda s: framexml.open_combo_option(s, 1), 'class ~= "ROGUE"'),
                    (framexml.CONSTANTS_LUA, framexml.hero_class_color, "r = 0.96, g = 0.55, b = 0.73"),
                    (framexml.RAIDUI_LUA, framexml.open_raid_pets, 'fileName == "WARLOCK" ) then'),
                    (framexml.PAPERDOLL_LUA, framexml.open_pet_bonus, '\tunitClass = strupper(unitClass);\n\tif( unitClass == "WARLOCK" )'),
                    (framexml.UIPARENT_LUA, framexml.open_bar_row, 'for i=1, GetNumShapeshiftForms() do'),
                    (framexml.UIPARENT_LUA, framexml.pet_talents_key, 'PlayerTalentFrame_Toggle(false, GetActiveTalentGroup());'),
                    (framexml.PETBAR_LUA, framexml.open_pet_bar_row, '_G["ShapeshiftButton"..GetNumShapeshiftForms()]:GetRight() + 20;\n\telseif')):
                fx_text = files.find(path)[0].decode("utf-8", "surrogateescape")
                fx_new, fx_changed = edit(fx_text)
                name_only = path.split(chr(92))[-1]
                lf = lambda s: s.replace(chr(13) + chr(10), chr(10))
                check("%s: the class gate is opened" % name_only,
                      fx_changed and lf(fx_new).count(gate) < lf(fx_text).count(gate)
                      and lf(fx_text).count(gate) > 0)
                check("%s: opening it again changes nothing" % name_only, not edit(fx_new)[1])
            check("the Hero color is the one the nameplate patch writes",
                  "r = %.2f, g = %.2f, b = %.2f" % tuple(c / 255 for c in framexml.HERO_RGB)
                  in framexml.hero_class_color(files.find(framexml.CONSTANTS_LUA)[0]
                                               .decode("utf-8", "surrogateescape"))[0]
                  and exepatch.HERO_COLOR[0][2].split()[:3]
                  == ["%02X" % c for c in reversed(framexml.HERO_RGB)])

            # The locale archive as the installer builds it: every file in it is
            # one uninstall recognises as ours, and each class-icon atlas has the
            # emblem on the Paladin cell and nothing else touched.
            import install as installer
            locale_payload = installer.build_locale_patch(files, "Hero", [], locale,
                                                          theme=True, icon=True)
            from install import _is_ours as _ours
            check("every file in the locale archive is one uninstall knows",
                  all(_ours(n.lower()) for n in locale_payload),
                  ", ".join(n for n in locale_payload if not _ours(n.lower())))
            ui_built = locale_payload.get(framexml.UIPARENT_LUA, b"").decode("utf-8", "surrogateescape")
            check("UIParent.lua in the archive carries both of its edits",
                  "function ShapeshiftBar_RowRight()" in ui_built
                  and "PlayerTalentFrame_Toggle(true, 1);" in ui_built)
            for atlas_path in (installer.CLASSICONS_INGAME, installer.CLASSICONS_CREATE,
                               installer.CLASSICONS_SCORE):
                atlas_name = atlas_path.split(chr(92))[-1]
                if atlas_path not in locale_payload:
                    check("%s: the Hero emblem is painted" % atlas_name, False, "not in the archive")
                    continue
                aw, ah, new_px = blp.decode_blp(locale_payload[atlas_path])
                sw2, sh2, old_px = blp.decode_blp(files.find(atlas_path)[0])

                # how many sampled pixels changed at all (the atlas is written
                # uncompressed, so an untouched cell comes back exactly)
                def cell_diff(x0, y0, cw=aw // 4, ch=ah // 4):
                    moved = 0
                    for y in range(y0, y0 + ch, 2):
                        for x in range(x0, x0 + cw, 2):
                            i = ((y * aw) + x) * 4
                            if new_px[i:i + 4] != old_px[i:i + 4]:
                                moved += 1
                    return moved
                paladin = cell_diff(0, ah // 2)
                # Warrior (top left) and Death Knight (beside the Paladin)
                others = cell_diff(0, 0) + cell_diff(aw // 4 + 2, ah // 2)
                cell_px = (aw // 8) * (ah // 8)
                check("%s: the Hero emblem is on the Paladin cell" % atlas_name,
                      (aw, ah) == (sw2, sh2) and paladin > cell_px // 4,
                      "%d of %d sampled pixels changed" % (paladin, cell_px))
                check("%s: the other class cells are left alone" % atlas_name,
                      others == 0, "%d sampled pixels changed" % others)

            # --- Overpower on a dodge, not a combo point -------------------
            # The server opens Overpower with aura state 21 and has taken its
            # finishing-move flag off; the client copy must agree or it asks for
            # a combo point the server no longer gives. Sinister Strike, and the
            # NPC copies of Overpower (not class spells), stay as they were.
            gated_dbc, gated = dbc.gate_overpower_on_dodge(spell_dbc, class_spells)

            def overpower_cols(blob, spell_id):
                for index in range(sc):
                    row = struct.unpack_from("<%dI" % sf, blob, 20 + index * sr)
                    if row[0] == spell_id:
                        return (row[5] & dbc.SPELL_ATTR1_FINISHING_MOVE_DAMAGE, row[20])
                return None

            op_before, op_after = overpower_cols(spell_dbc, 7384), overpower_cols(gated_dbc, 7384)
            check("Overpower was a finishing move with no aura state before",
                  op_before == (dbc.SPELL_ATTR1_FINISHING_MOVE_DAMAGE, 0), "%s" % (op_before,))
            check("Overpower needs no combo point and waits on aura state 21 after",
                  op_after == (0, dbc.OVERPOWER_AURA_STATE) == (0, 21), "%s, %d row(s) changed" % (op_after, gated))
            # the state must be one nothing else has ever used: no spell names it
            used_by = []
            for index in range(sc):
                row = struct.unpack_from("<%dI" % sf, spell_dbc, 20 + index * sr)
                if dbc.OVERPOWER_AURA_STATE in (row[20], row[21], row[22], row[23]):
                    used_by.append(row[0])
            check("no stock spell uses Overpower's aura state in any aura-state column",
                  not used_by, "used by %s" % used_by[:5])
            # 3.3.5 Overpower has one rank. 7887, 11584 and 11585 are pre-3.0
            # rows no class line teaches, so like the NPC copies they are left be.
            check("the old pre-3.0 Overpower ranks are not class spells and stay as they were",
                  all(r not in class_spells and overpower_cols(gated_dbc, r) == overpower_cols(spell_dbc, r)
                      for r in (7887, 11584, 11585)))
            check("Sinister Strike is untouched",
                  overpower_cols(gated_dbc, 1752) == overpower_cols(spell_dbc, 1752))
            npc_rows = []
            for index in range(sc):
                row = struct.unpack_from("<%dI" % sf, spell_dbc, 20 + index * sr)
                if row[208] == 4 and row[209] & 4 and row[0] not in class_spells:
                    npc_rows.append(row[0])
            check("NPC copies of Overpower keep their combo point",
                  npc_rows and all(overpower_cols(gated_dbc, r) == overpower_cols(spell_dbc, r) for r in npc_rows),
                  "%d NPC row(s)" % len(npc_rows))
            check("the Overpower pass is idempotent",
                  dbc.gate_overpower_on_dodge(gated_dbc, class_spells)[1] == 0)

            # The cost floor: the client refuses to SEND a cast it thinks you
            # cannot afford, and it cannot count a cross-class talent any more
            # than it can in a tooltip. Lowering its copy hands the decision to
            # the server, which is the only side that knows the real cost.
            talent_raw = files.find(TALENT)[0]
            cost_dbc, cost_lowered = dbc.lower_talent_reduced_costs(
                spell_dbc, talent_raw, class_spells)
            check("a talent-reduced cost is lowered in the client's copy",
                  cost_lowered > 0, "%d row(s)" % cost_lowered)

            def _cost(raw, spell):
                rc2, _fc2, rs2, _s2 = dbc.parse_header(raw)
                for n2 in range(rc2):
                    b2 = 20 + n2 * rs2
                    if struct.unpack_from("<I", raw, b2)[0] == spell:
                        return struct.unpack_from("<I", raw, b2 + 42 * 4)[0]
                return None

            tc_before, tc_after = _cost(spell_dbc, 8204), _cost(cost_dbc, 8204)
            check("Thunder Clap can be started at its talented price",
                  tc_before == 200 and tc_after is not None and tc_after <= 160,
                  "%s -> %s (x10)" % (tc_before, tc_after))

            # Glyphs are modifiers no talent row lists. Glyph of Resonating
            # Power takes 5 more rage off Thunder Clap, on top of Improved
            # Thunder Clap and Focused Rage: 20 - 4 - 3 = 13, then 8.
            glyph_raw = files.find("DBFilesClient\\GlyphProperties.dbc")[0]
            glyph_spells = dbc.glyph_spell_ids(glyph_raw)
            check("the glyph spells are read out of GlyphProperties.dbc",
                  58356 in glyph_spells, "%d glyph spell(s)" % len(glyph_spells))
            glyph_dbc, _n = dbc.lower_talent_reduced_costs(
                spell_dbc, talent_raw, class_spells, extra_modifier_spells=glyph_spells)
            tc_talent, tc_glyph = _cost(cost_dbc, 47502), _cost(glyph_dbc, 47502)
            check("a glyph lowers the client's cost floor",
                  tc_talent == 130 and tc_glyph == 80,
                  "Thunder Clap %s -> %s (x10)" % (tc_talent, tc_glyph))
            install_src = open(os.path.join(HERE, "install.py"), encoding="utf-8").read()
            check("the installer hands the glyph spells to both floors",
                  install_src.count("extra_modifier_spells=modifier_spells") == 2
                  and "glyph_spell_ids" in install_src)

            # A general talent of another class reaching a spell (the talent
            # reach manifest): no rogue talent takes 50% off Sinister Strike's
            # flat energy cost, so only the reach entry can.
            reach_dbc, _n = dbc.lower_talent_reduced_costs(
                spell_dbc, talent_raw, class_spells, reach=[(frozenset({1752}), False, -50)])
            ss_plain, ss_reach = _cost(cost_dbc, 1752), _cost(reach_dbc, 1752)
            check("a general talent of another class lowers the client's cost floor",
                  ss_plain and ss_reach is not None and ss_reach <= ss_plain // 2 + 1,
                  "Sinister Strike %s -> %s energy" % (ss_plain, ss_reach))
            installer_reach = __import__("install").talent_reach()
            check("the installer reads the talent reach manifest",
                  bool(installer_reach.get(14)), "%d cost entries" % len(installer_reach.get(14, [])))

            raised = vanished = 0
            rcc, _fcc, rsc, _sc = dbc.parse_header(cost_dbc)
            for n3 in range(rcc):
                b3 = 20 + n3 * rsc
                was = struct.unpack_from("<I", spell_dbc, b3 + 42 * 4)[0]
                now = struct.unpack_from("<I", cost_dbc, b3 + 42 * 4)[0]
                if now > was:
                    raised += 1
                if was and not now:
                    vanished += 1
            check("no cost is ever raised", raised == 0, "%d raised" % raised)
            check("no cost line is removed", vanished == 0,
                  "a zero cost prints nothing for the addon to correct")
            check("re-running the cost floor changes nothing further",
                  dbc.lower_talent_reduced_costs(cost_dbc, talent_raw, class_spells,
                                                 stock_costs=spell_dbc)[1] == 0)

            # TalentTab.dbc is deliberately NOT patched. Opening every tree to
            # every class made GetNumTalentTabs report 31, and
            # PanelTemplates_UpdateTabs then indexed PlayerTalentFrameTab5,
            # which does not exist -- the talent window came up empty and threw.
            raw_tt, tt_source = files.find(TALENTTAB)
            check("TalentTab.dbc resolved", bool(raw_tt), os.path.basename(tt_source))
            check("TalentTab.dbc is left alone",
                  TALENTTAB not in installer_payload_names(files),
                  "the stock talent frame reads GetNumTalentTabs off it")

            kept = 0
            out_of_column = 0
            for index in range(sc):
                before = struct.unpack_from("<%dI" % sf, raw_spell, 20 + index * sr)
                after = struct.unpack_from("<%dI" % sf, spell_dbc, 20 + index * sr)
                if after[50] or after[51] or after[222] or after[223]:
                    kept += 1
                if before != after:
                    for column in range(sf):
                        if before[column] != after[column] and column not in (50, 51, 222, 223):
                            out_of_column += 1
            check("only the two tool columns changed", not out_of_column,
                  "%d stray edit(s)" % out_of_column)
            check("professions keep their tools", kept > 100,
                  "%d rows still require one" % kept)

            _again_spell, cleared_again = dbc.clear_spell_tools(spell_dbc, class_spells)
            check("Spell.dbc tool patch idempotent", not cleared_again,
                  "%d cleared on second pass" % cleared_again)

            # Auto Shot is taught to every Hero, and its stock icon is the
            # whirlwind the client hides under a hunter's bow.
            icon_raw = files.find(elemental.SPELLICON)[0]
            icon_dbc, reiconed = dbc.set_spell_icons(spell_dbc, icon_raw)
            ic, _icf, irs, _iss = dbc.parse_header(icon_raw)
            icon_names = {}
            for index in range(ic):
                icon_id, name_off = struct.unpack_from("<2I", icon_raw, 20 + index * irs)
                icon_names[icon_id] = dbc.read_string(icon_raw[20 + ic * irs:], name_off)

            def spell_icon(blob, spell_id):
                for index in range(sc):
                    if struct.unpack_from("<I", blob, 20 + index * sr)[0] == spell_id:
                        return icon_names.get(struct.unpack_from(
                            "<I", blob, 20 + index * sr + dbc.SPELL_ICON_COLUMN * 4)[0])
                return None

            check("Auto Shot draws a bow",
                  spell_icon(icon_dbc, 75) == dbc.SPELL_ICON_OVERRIDES[75],
                  "%s -> %s" % (spell_icon(spell_dbc, 75), spell_icon(icon_dbc, 75)))
            stray = sum(1 for index in range(sc)
                        if spell_dbc[20 + index * sr:20 + (index + 1) * sr]
                        != icon_dbc[20 + index * sr:20 + (index + 1) * sr]) - reiconed
            check("only the overridden spells change icon",
                  reiconed == len(dbc.SPELL_ICON_OVERRIDES) and stray == 0,
                  "%d changed, %d stray" % (reiconed, stray))
            check("Spell.dbc icon patch idempotent",
                  not dbc.set_spell_icons(icon_dbc, icon_raw)[1])
            check("the nemesis mark draws a skull",
                  spell_icon(icon_dbc, 21391) == dbc.SPELL_ICON_OVERRIDES[21391],
                  "%s -> %s" % (spell_icon(spell_dbc, 21391), spell_icon(icon_dbc, 21391)))

            # The nemesis mark reads "Nemesis" in every locale column, and its
            # debuff tooltip says what it is; nothing else's text moves.
            named_dbc, renamed = dbc.rename_spells(spell_dbc)
            nc, _nf, nrs, _nss = dbc.parse_header(named_dbc)
            nstrings = named_dbc[20 + nc * nrs:]
            mark_row = next(named_dbc[20 + i * nrs:20 + (i + 1) * nrs] for i in range(nc)
                            if struct.unpack_from("<I", named_dbc, 20 + i * nrs)[0] == 21391)
            texts = {dbc.read_string(nstrings, struct.unpack_from("<I", mark_row, (dbc.SPELL_NAME_COLUMN + c) * 4)[0])
                     for c in range(dbc.SPELL_LOCALES)}
            tips = {dbc.read_string(nstrings, struct.unpack_from("<I", mark_row, (dbc.SPELL_TOOLTIP_COLUMN + c) * 4)[0])
                    for c in range(dbc.SPELL_LOCALES)}
            check("the nemesis mark is named Nemesis in every locale",
                  renamed == len(dbc.SPELL_RENAMES) and texts == {"Nemesis"},
                  "%d renamed, names %s" % (renamed, sorted(texts)))
            check("and its debuff tooltip says what it is",
                  tips == {dbc.SPELL_RENAMES[21391][1]}, "tooltips %s" % sorted(tips))
            moved = sum(1 for i in range(nc)
                        if struct.unpack_from("<I", named_dbc, 20 + i * nrs)[0] != 21391
                        and named_dbc[20 + i * nrs:20 + (i + 1) * nrs] != spell_dbc[20 + i * sr:20 + (i + 1) * sr])
            check("no other spell's row changes",
                  moved == len([s for s in dbc.SPELL_RENAMES if s != 21391]), "%d moved" % moved)
            check("Spell.dbc rename idempotent", not dbc.rename_spells(named_dbc)[1])
            vendetta = next(named_dbc[20 + i * nrs:20 + (i + 1) * nrs] for i in range(nc)
                            if struct.unpack_from("<I", named_dbc, 20 + i * nrs)[0] == 36779)
            check("Swear Vendetta is named", dbc.read_string(nstrings, struct.unpack_from(
                "<I", vendetta, dbc.SPELL_NAME_COLUMN * 4)[0]) == "Swear Vendetta")
            check("Swear Vendetta draws its vendetta icon",
                  spell_icon(icon_dbc, 36779) == dbc.SPELL_ICON_OVERRIDES[36779])

            # Its cooldown, look and cleared second target, and nothing else.
            fielded, refielded = dbc.set_spell_fields(spell_dbc)
            row = next(fielded[20 + i * sr:20 + (i + 1) * sr] for i in range(sc)
                       if struct.unpack_from("<I", fielded, 20 + i * sr)[0] == 36779)
            want = dbc.SPELL_FIELD_OVERRIDES[36779]
            check("Swear Vendetta: cooldown, look and second target set",
                  refielded == 1 and all(struct.unpack_from("<I", row, c * 4)[0] == v for c, v in want.items()),
                  ", ".join("%d=%d" % (c, struct.unpack_from("<I", row, c * 4)[0]) for c in want))
            strays = sum(1 for i in range(sc)
                         if fielded[20 + i * sr:20 + (i + 1) * sr] != spell_dbc[20 + i * sr:20 + (i + 1) * sr]) - 1
            check("no other spell's columns move", strays == 0, "%d stray" % strays)
            check("Spell.dbc field patch idempotent", not dbc.set_spell_fields(fielded)[1])

            # --- elemental variants ------------------------------------------
            # The generated spell rows must land in THIS client's Spell.dbc,
            # with the base's swing kit and an element impact, and the painted
            # icons must decode. Skipped, not failed, when no manifest ships.
            manifest_file = elemental.manifest_path()
            if os.path.exists(manifest_file):
                manifest = elemental.load_manifest(manifest_file)
                variants = manifest["variants"]
                payload = {SKILLLINEABILITY: sla_dbc, SPELL: spell_dbc}
                notes = []
                elemental.apply(files, payload, manifest, notes, want_icons=True)
                check("elemental: Spell.dbc produced", elemental.SPELL in payload,
                      "%d variant(s)" % len(variants))
                if elemental.SPELL in payload and variants:
                    raw_spell, _src = files.find(elemental.SPELL)
                    c0, _f, r0, _s = dbc.parse_header(raw_spell)
                    c1, f1, r1, _s1 = dbc.parse_header(payload[elemental.SPELL])
                    check("elemental: one row per variant appended",
                          c1 == c0 + len(variants) and f1 == 234 and r1 == r0,
                          "%d -> %d rows" % (c0, c1))
                    strings = dbc_strings(payload[elemental.SPELL])
                    row = struct.unpack_from("<234I", payload[elemental.SPELL], 20 + (c1 - 1) * r1)
                    wanted = variants[-1]["name"]
                    check("elemental: last row names %s" % wanted,
                          dbc.read_string(strings, row[136]) == wanted,
                          dbc.read_string(strings, row[136]))
                    check("elemental: last row is the variant's school",
                          row[225] == int(variants[-1]["fields"].get("225", 0)),
                          "school mask %d" % row[225])
                check("elemental: SpellVisual.dbc produced", elemental.SPELLVISUAL in payload)
                sc0, _f, sr0, _s = dbc.parse_header(sla_dbc)
                sc1, _f, sr1, _s = dbc.parse_header(payload[SKILLLINEABILITY])
                check("elemental: SkillLineAbility rows appended to the patched table",
                      sc1 == sc0 + sum(1 for v in variants if v.get("sla")),
                      "%d -> %d rows" % (sc0, sc1))
                icons = [k for k in payload if k.lower().startswith(elemental.ICON_DIR.lower() + "cw_")]
                if blp.have_pillow():
                    check("elemental: icons painted", bool(icons), "%d icon(s)" % len(icons))
                    if icons:
                        w, h, _rgba = blp.decode_blp(payload[icons[0]])
                        check("elemental: painted icon decodes", (w, h) == (64, 64), "%dx%d" % (w, h))
                        check("elemental: SpellIcon.dbc produced", elemental.SPELLICON in payload)
                else:
                    check("elemental: no icons without Pillow, base icons kept", not icons)
                for note in notes:
                    print("       %s" % note.strip())

                # --- Death Knight low ranks, on top of those rows --------------
                # The low ranks of an elemental strike are clones of its rank 1,
                # so they need the elemental rows in the same payload.
                low_file = lowranks.manifest_path()
                if os.path.exists(low_file):
                    low = lowranks.load_manifest(low_file)
                    before, _f, rec, _s = dbc.parse_header(payload[SPELL])
                    sla_before, _f, _r, _s = dbc.parse_header(payload[SKILLLINEABILITY])
                    lowranks.apply(files, payload, low, notes)
                    after, _f, _r, _s = dbc.parse_header(payload[SPELL])
                    check("low ranks: every rank lands in this client's Spell.dbc",
                          after == before + len(low["spells"]), "%d -> %d rows" % (before, after))
                    strings = dbc_strings(payload[SPELL])
                    ranks = {}
                    for i in range(after):
                        row = struct.unpack_from("<234I", payload[SPELL], 20 + i * rec)
                        ranks[row[0]] = (dbc.read_string(strings, row[153]), row[38])
                    # the server teaches them only with DeathKnight.EarlyLevels,
                    # which no installer can see: the addon renumbers, not this
                    check("low ranks: the stock ranks keep their own text",
                          ranks.get(45477, ("",))[0] == "Rank 1",
                          "Icy Touch reads %r" % ranks.get(45477, ("?",))[0])
                    check("low ranks: the rune spells take a weapon of any level",
                          all(ranks.get(e["id"], ("", 0))[1] == 1 for e in low["level_edits"]))
                    sla_after, _f, _r, _s = dbc.parse_header(payload[SKILLLINEABILITY])
                    check("low ranks: one spellbook row per rank",
                          sla_after == sla_before + len(low["spells"]), "%d -> %d" % (sla_before, sla_after))
                else:
                    print("  [skip] low ranks: no low_ranks_manifest.json shipped")
            else:
                print("  [skip] elemental: no elemental_manifest.json shipped")

            check("every race still creatable",
                  {race for race, _klass in pairs} == set(dbc.PLAYABLE_RACES))

            # --- GlueStrings ------------------------------------------------
            raw, source = files.find(GLUESTRINGS)
            text = raw.decode("utf-8", "surrogateescape")
            new_text, replaced = gluestrings.rewrite(text, "Hero")
            check("class strings rewritten", len(replaced) >= 20,
                  "%d keys from %s" % (len(replaced), os.path.basename(source)))
            check("unrelated strings untouched",
                  text.count("REALM_LIST") == new_text.count("REALM_LIST"))
            check("no key lost", len(text.splitlines()) == len(new_text.splitlines()))

            # --- CharacterCreate hide-class hook ----------------------------
            raw, source = files.find(CHARCREATE_LUA)
            lua = raw.decode("utf-8", "surrogateescape")
            hooked = charcreate.add_hide_class_hook(lua)
            check("hide-class hook appended",
                  "ClasslessWildcard_HideClass" in hooked
                  and "function CharacterCreateEnumerateClasses(" in hooked)
            check("hide-class hook idempotent",
                  charcreate.add_hide_class_hook(hooked) == hooked)

            # --- CharStartOutfit armored look -------------------------------
            raw, source = files.find(CHARSTARTOUTFIT)
            new_dbc, updated, added = outfit.build_hero_outfit(raw, 2)
            oc, of, orc, oss = struct.unpack_from("<4I", new_dbc, 4)
            check("outfit rows present for every race+gender",
                  updated + added == 20, "%d updated + %d added" % (updated, added))
            # no head slot (invtype 1) on the human-male Hero row
            def _row(data, race, gender, cls):
                rc = struct.unpack_from("<I", data, 4)[0]
                rs = struct.unpack_from("<I", data, 12)[0]
                for i in range(rc):
                    b = 20 + i * rs
                    r, c, g, o = struct.unpack_from("<4B", data, b + 4)
                    if r == race and g == gender and c == cls:
                        return struct.unpack_from("<%di" % (rs // 4), data, b)
                return None
            hm = _row(new_dbc, 1, 0, 2)  # human male Paladin (Hero)
            check("Hero outfit keeps the face (no helmet)",
                  hm is not None and all(hm[50 + k] != 1 for k in range(24)))

            # --- Hero icon BLP ----------------------------------------------
            atlas = blp.render_hero_class_atlas()
            if atlas is None:
                print("  [skip] Pillow not installed; no Hero-icon check")
            else:
                mo = [x for x in struct.unpack_from("<16I", atlas, 20) if x]
                ml = [x for x in struct.unpack_from("<16I", atlas, 84) if x]
                check("BLP header matches genuine (01 08 08 01)",
                      atlas[8:12] == bytes.fromhex("01080801"))
                check("BLP full mip chain + self-consistent",
                      len(mo) == 9 and len(atlas) == mo[-1] + ml[-1])

            # --- our items in the client's own Item.dbc ---------------------
            # A stock item's icon draws before the server is ever asked because
            # Item.dbc holds its class, display and slot. A custom item has no
            # row, so nothing can draw it until an item query returns, and a bag
            # addon rendering from its own saved slot list paints a question
            # mark instead.
            import json as _json
            man = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "items_manifest.json")
            if not os.path.isfile(man):
                check("items_manifest.json is shipped", False, "not found")
            else:
                with open(man, encoding="utf-8") as fh:
                    want_items = _json.load(fh)["items"]
                item_raw, item_src = files.find(ITEM)
                item_dbc, n_added, n_skip = dbc.append_items(item_raw, want_items)
                check("Item.dbc resolved", bool(item_raw), os.path.basename(item_src))
                check("every classless item gets an Item.dbc row",
                      n_added == len(want_items) and n_skip == 0,
                      "%d added, %d skipped of %d" % (n_added, n_skip, len(want_items)))

                irows, ifields, irec, _is = dbc.parse_header(item_dbc)
                byid = {}
                for n4 in range(irows):
                    b4 = 20 + n4 * irec
                    byid[struct.unpack_from("<I", item_dbc, b4)[0]] =                         struct.unpack_from("<8i", item_dbc, b4)
                stock_before, _f, _r, _s5 = dbc.parse_header(item_raw)
                check("no stock item row is disturbed",
                      irows == stock_before + len(want_items))

                wrong = []
                for it in want_items:
                    row = byid.get(it["entry"])
                    if not row:
                        wrong.append("%d absent" % it["entry"])
                    elif (row[1], row[2], row[5], row[6]) != (
                            it["cls"], it["sub"], it["display"], it["inv"]):
                        wrong.append("%d wrote %s" % (it["entry"], row[1:]))
                check("each row carries the item's own class, display and slot",
                      not wrong, "%s" % (wrong[:3] if wrong else "all %d" % len(want_items)))

                check("re-running the append adds nothing twice",
                      dbc.append_items(item_dbc, want_items)[1] == 0)

            # --- the installer's own wiring ---------------------------------
            # Everything above tests a transform in isolation, which is exactly
            # how install.py shipped a step that handed TalentTab's bytes to the
            # SkillLineAbility reader. Run the real assembler and check each
            # table it produced is the table it claims to be.
            import install as installer
            plan = []
            try:
                built = installer.build_data_patch(files, "Hero", plan, theme=True)
                check("build_data_patch runs end to end", True,
                      "%d file(s)" % len(built))
            except Exception as error:
                built = {}
                check("build_data_patch runs end to end", False,
                      "%s: %s" % (type(error).__name__, error))

            expect = {
                installer.CHRCLASSES: dbc.CHRCLASSES_FIELDS,
                installer.SKILLRACECLASSINFO: dbc.SKILLRACECLASSINFO_FIELDS,
                installer.SKILLLINEABILITY: dbc.SKILLLINEABILITY_FIELDS,
                installer.SPELL: dbc.SPELL_FIELDS,
                installer.CHARSECTIONS: dbc.CHARSECTIONS_FIELDS,
            }
            missing = [k for k in expect if k not in built]
            check("every table the installer patches is in the payload",
                  not missing, "missing: %s" % (missing or "none"))
            wrong = []
            for table, fields in expect.items():
                if table not in built:
                    continue
                _rows, got, _size, _str = dbc.parse_header(built[table])
                if got != fields:
                    wrong.append("%s has %d fields, expected %d"
                                 % (os.path.basename(table), got, fields))
            check("each patched table has its own field count",
                  built and not wrong,
                  "; ".join(wrong) if wrong else
                  ("all match" if built else "nothing was built"))
            if installer.CHARSECTIONS in built:
                lost = dbc.client_index_misses(built[installer.CHARSECTIONS])
                painted_built = [n for n in built if dkfaces.is_generated_name(n)]
                check("the installer's CharSections loses no row to the client's index",
                      not lost, "%d unreachable" % len(lost))
                check("the installer ships the painted faces",
                      len(painted_built) > 0, "%d textures" % len(painted_built))
            check("CharBaseInfo present (not a DBC layout)",
                  installer.CHARBASEINFO in built)

            # --- archives ---------------------------------------------------
            payload = {CHRCLASSES: patched, CHARBASEINFO: combos,
                       SKILLRACECLASSINFO: opened_dbc, SKILLLINEABILITY: sla_dbc}
            # the locale archive carries the DBCs as well: it is the one Wow.exe
            # loads above the client's own patch-<loc>-N archives, so a DBC that
            # only sits in patch-Z.MPQ is shadowed and never seen
            glue = {GLUESTRINGS: new_text.encode("utf-8", "surrogateescape")}
            glue.update(payload)
            # prove the shadowing claim against THIS client's chain: for every
            # DBC we patch, the stock copy must resolve from a locale archive,
            # which is exactly why the base patch alone could never win
            shadowed_by_locale = []
            for dbc_name in (CHRCLASSES, CHARBASEINFO, SKILLRACECLASSINFO, SKILLLINEABILITY):
                _r, src_arch = files.find(dbc_name)
                in_locale = os.sep + locale + os.sep in src_arch or ("-%s" % locale) in os.path.basename(src_arch)
                shadowed_by_locale.append(in_locale)
            check("stock DBCs live in locale archives (so ours must too)",
                  all(shadowed_by_locale),
                  "%d of %d resolve from a locale archive" % (sum(shadowed_by_locale), len(shadowed_by_locale)))
            with tempfile.TemporaryDirectory() as tmp:
                base = os.path.join(tmp, "patch-Z.MPQ")
                loc = os.path.join(tmp, "patch-%s-Z.MPQ" % locale)
                mpq.write_archive(base, payload)
                mpq.write_archive(loc, glue)

                for path, expected in ((base, payload), (loc, glue)):
                    archive = mpq.MPQArchive(path)
                    for name, original in expected.items():
                        check("roundtrip %s" % name.rsplit("\\", 1)[-1],
                              archive.read_file(name) == original)
                    check("listfile in %s" % os.path.basename(path),
                          b"(listfile)" in archive.read_file("(listfile)"))
                    archive.close()

                try:
                    import mpyq
                except ImportError:
                    print("  [skip] mpyq not installed; no cross-validation")
                else:
                    for path, expected in ((base, payload), (loc, glue)):
                        other = mpyq.MPQArchive(path)
                        try:
                            for name, original in expected.items():
                                check("mpyq agrees on %s" % name.rsplit("\\", 1)[-1],
                                      other.read_file(name) == original)
                        finally:
                            other.file.close()  # mpyq holds the handle open

    # --- exe ------------------------------------------------------------
    print("\n== Wow.exe")
    exe = None
    for name in ("Wow.exe", "WoW.exe", "wow.exe"):
        if os.path.isfile(os.path.join(wow, name)):
            exe = os.path.join(wow, name)
            break
    if not exe:
        check("Wow.exe present", False)
    else:
        state, offset, digest, label = exepatch.inspect(exe)
        # A client here may be pristine (patch sites found) or already patched
        # by a prior install (sites consumed). Both are healthy; only "unknown"
        # -- a client the pattern set does not fit -- is a failure.
        check("interface patch applies or is applied", state != exepatch.UNKNOWN,
              "state=%s%s" % (state, "" if label is None
                              else " (%s)" % label))
        # Patch a COPY, never the client: the eye glow site must end up as
        # 0x14 exactly once, and a restore must hand back the bytes we started
        # from. A copy already patched by an older install (interface sites
        # done, glow site not) has to pick the glow site up too.
        if state != exepatch.UNKNOWN:
            with open(exe, "rb") as handle:
                original = handle.read()
            glow_old = bytes.fromhex(exepatch.GLOW_SEARCH.replace(" ", ""))
            glow_new = bytes.fromhex(exepatch.GLOW_REPLACE.replace(" ", ""))
            with tempfile.TemporaryDirectory() as tmp:
                copy = os.path.join(tmp, "Wow.exe")
                with open(copy, "wb") as handle:
                    handle.write(original)
                summary = exepatch.apply(copy)
                with open(copy, "rb") as handle:
                    patched_exe = handle.read()
                check("eye glow site patched once",
                      patched_exe.count(glow_new) == 1
                      and patched_exe.count(glow_old) == 0, summary)
                rune_old = exepatch._bytes(exepatch.RUNE_SEARCH)
                rune_new = exepatch._bytes(exepatch.RUNE_REPLACE)
                check("rune readiness gate patched once",
                      patched_exe.count(rune_new) == 1
                      and patched_exe.count(rune_old) == 0, summary)
                check("patched copy reads as patched",
                      exepatch.inspect(copy)[0] == exepatch.PATCHED)
                check("the totem tool reads the shaman totems as carried",
                      exepatch._group_state(patched_exe, exepatch.TOTEM_TOOL) == "done",
                      exepatch._group_state(patched_exe, exepatch.TOTEM_TOOL))
                check("the class checks a Hero trips over are opened",
                      exepatch._group_state(patched_exe, exepatch.CLASS_GATES) == "done",
                      exepatch._group_state(patched_exe, exepatch.CLASS_GATES))
                check("nameplates give the Paladin slot the Hero color",
                      exepatch._group_state(patched_exe, exepatch.HERO_COLOR) == "done",
                      exepatch._group_state(patched_exe, exepatch.HERO_COLOR))
                changed = [i for i in range(len(original))
                           if original[i] != patched_exe[i]] \
                    if len(original) == len(patched_exe) else None
                glow_byte = patched_exe.find(glow_new) + 7
                # every byte that changed must sit inside a known site: an
                # interface or glow pattern where the original had it, or one
                # of the fixed-offset Face arrow / legacy skin arrow parts
                allowed = set()
                for search, replace, _core in exepatch._PATCHES:
                    sb = exepatch._bytes(search)
                    at = original.find(sb)
                    if at >= 0 and original.count(sb) == 1:
                        allowed.update(range(at, at + len(sb)))
                for group in (exepatch.FACE_ARROW, exepatch.LEGACY_SKIN_FACE, exepatch.TOTEM_TOOL,
                              exepatch.CLASS_GATES, exepatch.HERO_COLOR):
                    for offset, search, _replace in group:
                        allowed.update(range(offset, offset + len(exepatch._bytes(search))))
                check("Face arrow copy filter in place",
                      exepatch._group_state(patched_exe, exepatch.FACE_ARROW) == "done"
                      and exepatch._group_state(patched_exe, exepatch.LEGACY_SKIN_FACE) != "done",
                      exepatch._group_state(patched_exe, exepatch.FACE_ARROW))
                check("Face arrow filter uses the filled faces' first id",
                      exepatch.FILL_FIRST_ID == dbc.CHARSECTIONS_FILL_FIRST_ID
                      and all(code.count(exepatch.FILL_FIRST_ID.to_bytes(
                          4, "little").hex(" ").upper()) == 1
                          for code in (exepatch._FACE_COUNT, exepatch._FACE_FITS)),
                      "%d / %d" % (exepatch.FILL_FIRST_ID, dbc.CHARSECTIONS_FILL_FIRST_ID))
                # an exe a previous install fully patched changes nothing
                glow_pending = original.count(glow_old) == 1
                stray = [i for i in (changed or []) if i not in allowed]
                check("only the known sites changed",
                      changed is not None
                      and (glow_byte in changed) == glow_pending
                      and not stray,
                      "%s byte(s), %d outside a known site"
                      % (len(changed) if changed is not None
                         else "length changed", len(stray)))
                exepatch.restore(copy)
                with open(copy, "rb") as handle:
                    restored = handle.read()
                # apply backs the copy up before changing it, and restore puts
                # that back. A client an earlier install fully patched gives
                # apply nothing to do and so no backup: restore then reverses
                # every site in place, which must land on the stock exe.
                if "left alone" in summary:
                    backup = exepatch.backup_path(exe)
                    expected, label = (open(backup, "rb").read(), "the stock exe") \
                        if os.path.isfile(backup) else (None, "no stock copy to compare")
                else:
                    expected, label = original, "the exe apply started from"
                check("restore gives back %s" % label,
                      expected is not None and restored == expected)

    if exe:
        check_repack_exe(exe)

    check_arm64_patch(arm64_builds)

    print()
    if FAILURES:
        print("FAILED: %s" % ", ".join(FAILURES))
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
