#!/usr/bin/env python3
"""Work out the Hero patch for one Windows x64 build of dustins-client.

    python3 gen_x64_patch.py "B:/code/dustins-client/bin/Win/Wow64.exe"

dustins-client's Windows build is Wow64.exe (and WowClient64.exe, the same
client with a crash logger), which each player builds from source with MSVC,
so no two players need have the same file and there is no shipped table: the
installer works the patch out on the player's PC (learn()), checks it by
running the patched code (test_x64_patch.py), and keeps it in that PC's
x64_patch.local.json (lib/x64patch.py applies it). lib/exepatch.py makes the
same changes to Blizzard's Wow.exe 12340, and gen_arm64_patch.py to the Mac,
Switch and Android builds; each group here mirrors one of exepatch's (`twin`).

Each site is found by its function's decorated name, read from the .map the
link writes beside the program (/MAP; WoW/Source and Tools/WowClient ask for
it), and an exact run of instructions in it, matched against capstone's text
the expected number of times. Edits are written over whole instructions and
padded with nops; edits that need more room jump to a cave in the padding at
the end of .text, whose virtual size is raised to cover them (as exepatch does
on Wow.exe). Branches are encoded here, always in their 32-bit form; every
other instruction is assembled by keystone, which the installer installs on
demand with capstone and unicorn (all three have Windows wheels).

Running it prints the patch without keeping it; the installer calls learn().
"""

from __future__ import annotations

import bisect
import hashlib
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib import pe, x64patch  # noqa: E402
from gen_arm64_patch import (Anchor, Built, Code, Data, GenError, SiteMissing,  # noqa: E402
                             FILL_FIRST_ID, _CLASS_COLORS, _HERO, _PALADIN)

HEX = r"(0x[0-9a-f]+)"
NUM = r"0x[0-9a-f]+"

SIG = "?FrameXML_CheckSignature@@YAHPEBD0PEBEPEAE@Z"
READ_FILE = "?ReadFile@SFile@@SAHPEAUSArchive@@PEBDPEAPEAXPEAIIIPEAUSOVERLAPPED@@@Z"
UNLOAD = "?Unload@SFile@@SAHPEAX@Z"
MD5_INIT = "?MD5Init@@YAXPEAUMD5_CTX@@@Z"
NEXT_FACE = "?SetNextFace@CCharacterComponent@@QEAA_NW4COMPONENT_CONTEXT@@H@Z"
PREV_FACE = "?SetPrevFace@CCharacterComponent@@QEAA_NW4COMPONENT_CONTEXT@@H@Z"
NUM_COLORS = "?ComponentGetNumColors@@YAHPEAUst_race@@HHW4COMPONENT_VARIATIONS@@H@Z"
FLAGS_MATCH = "?ComponentFlagsMatch@@YA_NIW4COMPONENT_SELECTION@@@Z"
TOTEM = "?FindTotemCategory@CGBag_C@@QEAA_NHI@Z"
TOTEM_SEARCH = "?FindTotemCategory@CGBag_C@@QEAA_NHAEAH_NI@Z"
REGEN = "?DoPowerRegen@CGUnit_C@@QEAAXI@Z"
COMBO = "?Script_GetComboPoints@@YAHPEAUlua_State@@@Z"
CAN_GAIN_XP = "?CanGainXP@CGUnit_C@@QEBA_NXZ"
PERSONALITY = "?GetPetPersonality@CGUnit_C@@QEBAPEAVPetPersonalityRec@@XZ"
TRACKING = "?s_trackingTypes@CGMinimapFrame@@2QBUTrackingTypeInfo@@B"
DPS = "?AccumulateDpsStat@CGItemStatsSummary@@QEAAXPEBVItemStats_C@@@Z"
SCALING = "?FillOutScalingItem@CGItemStatsSummary@@QEAAXPEBVItemStats_C@@H@Z"
# the tooltip's feral line: MSVC keeps this static helper out of SetItem
FERAL_LINE = ("?AddItemSpellStatLines@@YAXPEAVCGTooltip@@PEBVItemStats_C@@PEAVCGPlayer_C@@"
              "PEBVScalingStatValuesRec@@PEBVScalingStatDistributionRec@@M@Z")
REAGENT = "?Spell_C_HasNoReagentCost@@YA_NPEAVCGPlayer_C@@PEBVSpellRec@@@Z"
RELIC = "?CanGoInSlot@CGItem_C@@SAHHIH@Z"
POWER = "?UnitPowerUpdateHandler@@YAHUWOWGUID@@IIPEBXPEAX@Z"

_PET_LOOKUP = [r"sub rsp, " + HEX, r"mov rcx, qword ptr \[rcx \+ 0x160\]", r"cmp dword ptr \[rcx \+ 0x114\], 0",
               r"je " + HEX, r"mov rcx, qword ptr \[rcx \+ 0x28\]", r"lea r8, \[rip \+ " + NUM + r"\]",
               r"mov r9d, " + NUM, r"mov edx, 0x10"]
_SIG_SIZE = [r"call {sym:%s}" % READ_FILE, r"test eax, eax", r"je " + HEX,
             r"cmp dword ptr \[rsp \+ " + NUM + r"\], 0x114", r"je " + HEX,
             r"mov rcx, qword ptr \[rsp \+ " + NUM + r"\]", r"call {sym:%s}" % UNLOAD, r"mov eax, 1$",
             r"jmp " + HEX, r"mov qword ptr \[rsp \+ " + HEX + r"\], rsi", r"lea rcx, \[rbp - " + NUM + r"\]",
             r"mov dl, 0x5c", r"mov qword ptr \[rsp \+ " + HEX + r"\], r14"]

# (name, exepatch twin, [form, ...]): as gen_arm64_patch.SITES
SITES = [
    ("signature", ("INTERFACE",), [
        # the reject paths for a missing .sig and one of the wrong size go to
        # the digest step, and the answer is 3 (valid): the build's own
        # DISABLE_SIGNATURE_CHECKS path. The digest step's exit restores rsi
        # and r14 from slots only the accepted path fills, so the cave fills
        # them first.
        [Anchor("digest", SIG, [r"call {sym:%s}" % UNLOAD, r"lea rcx, \[rsp \+ " + NUM + r"\]",
                                r"call {sym:%s}" % MD5_INIT], 1),
         Code(SIG, _SIG_SIZE, (2, 1, "je {cave:signature}"), cave="signature"),
         Code(SIG, _SIG_SIZE, (7, 1, "jmp {cave:signature}"), cave="signature"),
         Code(SIG, [r"neg eax", r"sbb eax, eax", r"add eax, 3"], (0, 2, "xor eax, eax"))],
        [Built(b"signature check OFF (built with WOWDECOMP_DISABLE_SIGNATURE_CHECKS",
               "built with WOWDECOMP_DISABLE_SIGNATURE_CHECKS: unsigned interface files load")],
    ]),
    ("glow", ("GLOW",), [
        # test byte ptr [rax + 0x28], 4 -> 0x14, as on Wow.exe
        [Code("?GeosRenderPrep@CCharacterComponent@@QEAAXXZ",
              [r"test byte ptr \[\w+ \+ 0x28\], 4", r"movzx \w+, \w+", r"cmovne \w+, \w+"], (0, 1, "imm8 0x14"))],
    ]),
    ("face-arrow", ("FACE_ARROW",), [
        [Code(symbol, [r"mov dword ptr \[rsp \+ 0x20\], \w+", r"call {sym:%s}" % NUM_COLORS, r"mov \w+, eax"],
              (1, 1, "call {cave:face_count}"), cave="face_count") for symbol in (NEXT_FACE, PREV_FACE)] +
        [Code(symbol, [r"test r12, r12", r"je " + HEX, r"mov ecx, dword ptr \[r12 \+ 0x28\]", r"mov edx, \w+",
                       r"call {sym:%s}" % FLAGS_MATCH], (2, 1, "call {cave:face_fits}"), cave="face_fits")
         for symbol in (NEXT_FACE, PREV_FACE)],
    ]),
    ("totem", ("TOTEM_TOOL",), [
        [Code(TOTEM, [r"test rdx, rdx", r"je " + HEX, r"mov eax, dword ptr \[rdx \+ 0x14\]", r"mov r9b, 1",
                      r"mov dword ptr \[rsp \+ " + NUM + r"\], eax", r"mov edx, dword ptr \[rdx \+ 0x10\]",
                      r"mov dword ptr \[rsp \+ 0x20\], r8d", r"lea r8, \[rsp \+ " + NUM + r"\]",
                      r"call {sym:%s}" % TOTEM_SEARCH], (2, 2, "jmp {cave:totem}"), cave="totem")],
    ]),
    ("rune", ("RUNE",), [
        # the runes come back for the active player whatever the bar
        [Code(REGEN, [r"cmp qword ptr \[\w+\], rax", r"jne " + HEX, r"cmp \w+, 6$", r"jne " + HEX], (3, 1, "nop"))],
    ]),
    ("combo", ("CLASS_GATES", 0), [
        [Code(COMBO, [r"movzx \w+, byte ptr \[\w+ \+ 0x45\]", r"cmp \w+, 4$", r"je " + HEX, r"cmp \w+, 0xb$",
                      r"jne " + HEX], (4, 1, "nop"))],
    ]),
    ("regen", ("CLASS_GATES", 1), [
        [Code(REGEN, [r"cmp byte ptr \[\w+ \+ 0x45\], 0xb", r"jne " + HEX, r"test \w+, \w+"], (1, 1, "nop"))],
    ]),
    ("cangainxp", ("CLASS_GATES", 2), [
        # a hunter pet is told by its focus bar, not by a Hunter owner
        [Code(CAN_GAIN_XP, _PET_LOOKUP, (4, 4, "cmp byte ptr [rcx + 0x47], 2; sete al; add rsp, {g0}; ret"))],
    ]),
    ("personality", ("CLASS_GATES", 3), [
        [Code(PERSONALITY, _PET_LOOKUP + [r"call " + HEX, r"test rax, rax", r"je " + HEX,
                                          r"mov rax, qword ptr \[rax \+ 0x160\]", r"cmp byte ptr \[rax \+ 0x45\], 3",
                                          r"jne " + HEX, r"mov ecx, dword ptr \[rip \+ " + NUM + r"\]"],
              (4, 4, "cmp byte ptr [rcx + 0x47], 2; jne {g1}; jmp {@14}"))],
    ]),
    ("track-poisons", ("CLASS_GATES", 4), [[Data(2 * 32 + 24, "10000000", "00000000", symbol=TRACKING)]]),
    ("track-ammo", ("CLASS_GATES", 5), [[Data(3 * 32 + 24, "1A000000", "00000000", symbol=TRACKING)]]),
    ("track-stable", ("CLASS_GATES", 6), [[Data(7 * 32 + 24, "08000000", "00000000", symbol=TRACKING)]]),
    ("feral-dps", ("CLASS_GATES", 7), [[Code(DPS, [r"cmp byte ptr \[\w+ \+ 0x45\], 0xb"], (0, 1, "imm8 2"))]]),
    ("feral-scaling", ("CLASS_GATES", 8), [[Code(SCALING, [r"cmp byte ptr \[\w+ \+ 0x45\], 0xb"], (0, 1, "imm8 2"))]]),
    ("feral-line", ("CLASS_GATES", 9), [[Code(FERAL_LINE, [r"cmp byte ptr \[\w+ \+ 0x45\], 0xb"], (0, 1, "imm8 2"))]]),
    ("reagent", ("CLASS_GATES", 10), [
        [Code(REAGENT, [r"test eax, eax", r"je " + HEX, r"cmp eax, dword ptr \[rip \+ " + NUM + r"\]",
                        r"jne " + HEX], (3, 1, "nop"))],
    ]),
    ("relic", ("CLASS_GATES", 11), [
        [Code(RELIC, [r"cmp eax, 0x1c", r"sete \w+", r"cmp \w+, \w+", r"jne " + HEX], (3, 1, "nop"))],
    ]),
    ("power-sync", ("CLASS_GATES", 12), [
        # health and power share one comparison here: the cave keeps the
        # prediction guard for health and for the bar's own pool only
        [Code(POWER, [r"cmp r8d, eax", r"jle " + HEX, r"mov rax, qword ptr \[rsi \+ 0x160\]"],
              (0, 2, "jmp {cave:power}"), cave="power")],
    ]),
    ("class-color", ("HERO_COLOR",), [[Data(8, _PALADIN, _HERO, find=_CLASS_COLORS)]]),
]

CAVES = {
    "signature": "mov qword ptr [rsp + {g3}], rsi; mov qword ptr [rsp + {g4}], r14; jmp {sym:digest}",
    # ComponentGetNumColors(race table rcx, race edx, sex r8d, variation r9d,
    # face [rsp+0x28]), then trailing copied rows (ids >= FILL_FIRST_ID) and
    # empty slots are not counted: exepatch's _FACE_COUNT
    "face_count": """
        mov eax, edx
        lea eax, [r8 + rax*2]
        imul rax, rax, 0x50
        add rax, rcx
        mov ecx, r9d
        shl rcx, 4
        add rax, rcx
        mov rcx, qword ptr [rax + 8]
        test rcx, rcx
        je face_count_zero
        mov edx, dword ptr [rax]
        movsxd r8, dword ptr [rsp + 0x28]
        cmp edx, r8d
        jle face_count_zero
        cmp edx, 1
        jl face_count_zero
        shl r8, 4
        add rcx, r8
        mov r9, qword ptr [rcx + 8]
        test r9, r9
        je face_count_zero
        mov eax, dword ptr [rcx]
    face_count_loop:
        cmp eax, 1
        jl face_count_zero
        lea r10d, [rax - 1]
        mov r11, qword ptr [r9 + r10*8]
        test r11, r11
        je face_count_next
        cmp dword ptr [r11], %d
        jb face_count_done
    face_count_next:
        mov eax, r10d
        jmp face_count_loop
    face_count_done:
        ret
    face_count_zero:
        xor eax, eax
        ret""" % FILL_FIRST_ID,
    # the face row's flags, or none for a copied row: exepatch's _FACE_FITS
    "face_fits": "mov ecx, dword ptr [r12 + 0x28]; cmp dword ptr [r12], %d; jb face_fits_keep; xor ecx, ecx; "
                 "face_fits_keep: ret" % FILL_FIRST_ID,
    # a shaman totem category (type 2) is carried: exepatch's TOTEM_TOOL
    "totem": "cmp dword ptr [rdx + 0x10], 2; jne totem_search; mov al, 1; jmp {end}; "
             "totem_search: mov eax, dword ptr [rdx + 0x14]; mov r9b, 1; jmp {next}",
    # r8d the server's value, eax the prediction, edi the pool (-2 health),
    # rsi the unit: a lower value is taken for a pool off the bar
    "power": "cmp r8d, eax; jg power_take; cmp edi, -2; je power_keep; mov rax, qword ptr [rsi + 0x160]; "
             "movzx eax, byte ptr [rax + 0x47]; cmp eax, edi; jne power_take; power_keep: jmp {g0}; "
             "power_take: jmp {@2}",
}

# ----------------------------------------------------------------- assembler

_CONDITIONS = {"jo": 0, "jno": 1, "jb": 2, "jc": 2, "jnae": 2, "jae": 3, "jnb": 3, "jnc": 3, "je": 4, "jz": 4,
               "jne": 5, "jnz": 5, "jbe": 6, "jna": 6, "ja": 7, "jnbe": 7, "js": 8, "jns": 9, "jp": 10,
               "jnp": 11, "jl": 12, "jnge": 12, "jge": 13, "jnl": 13, "jle": 14, "jng": 14, "jg": 15, "jnle": 15}


def _items(text):
    items = []
    for raw in re.split(r"[;\n]", text):
        line = raw.strip()
        while True:
            m = re.match(r"([A-Za-z_]\w*):\s*(.*)", line)
            if not m or m.group(1) in _CONDITIONS:
                break
            items.append(("label", m.group(1)))
            line = m.group(2).strip()
        if line:
            items.append(("ins", line))
    return items


def _branch(mnemonic, target, pc):
    """jmp, call or a jcc to `target` from `pc`, always the 32-bit form."""
    if mnemonic in ("jmp", "call"):
        size = 5
        head = b"\xE9" if mnemonic == "jmp" else b"\xE8"
    elif mnemonic in _CONDITIONS:
        size = 6
        head = bytes([0x0F, 0x80 + _CONDITIONS[mnemonic]])
    else:
        return None
    rel = target - (pc + size)
    if not -0x80000000 <= rel < 0x80000000:
        raise GenError("%s at %#x cannot reach %#x" % (mnemonic, pc, target))
    return head + struct.pack("<i", rel)


_KS = None


def _keystone(text):
    global _KS
    if _KS is None:
        import keystone
        _KS = keystone.Ks(keystone.KS_ARCH_X86, keystone.KS_MODE_64)
    encoding, _count = _KS.asm(text, 0)
    if not encoding:
        raise GenError("keystone cannot assemble '%s'" % text)
    return bytes(encoding)


def assemble(text, addr):
    """Machine code for `text` placed at `addr`: labels allowed, branches to
    a number or a label encoded here (32-bit forms), the rest by keystone."""
    items = _items(text)
    sizes = []
    for kind, value in items:
        if kind == "label":
            sizes.append(0)
            continue
        parts = value.split(None, 1)
        if parts[0] in ("jmp", "call") or parts[0] in _CONDITIONS:
            if len(parts) == 2 and (re.fullmatch(r"0x[0-9a-f]+|\d+", parts[1]) or
                                    re.fullmatch(r"[A-Za-z_]\w*", parts[1])):
                sizes.append(5 if parts[0] in ("jmp", "call") else 6)
                continue
        sizes.append(len(_keystone(value)))
    labels, pc = {}, addr
    for (kind, value), size in zip(items, sizes):
        if kind == "label":
            labels[value] = pc
        pc += size
    out, pc = b"", addr
    for (kind, value), size in zip(items, sizes):
        if kind == "label":
            continue
        parts = value.split(None, 1)
        target = None
        if len(parts) == 2 and (parts[0] in ("jmp", "call") or parts[0] in _CONDITIONS):
            target = labels.get(parts[1])
            if target is None and re.fullmatch(r"0x[0-9a-f]+|\d+", parts[1]):
                target = int(parts[1], 0)
        code = _branch(parts[0], target, pc) if target is not None else _keystone(value)
        if len(code) != size:
            raise GenError("'%s' changed size between passes" % value)
        out += code
        pc += size
    return out


# --------------------------------------------------------------------- build

class Build:
    """Wow64.exe (or WowClient64.exe) with the map its link wrote."""

    platform = "win64"

    def __init__(self, path, map_file=None):
        import capstone
        with open(path, "rb") as handle:
            self.data = handle.read()
        self.image = pe.Pe(self.data)
        map_file = map_file or pe.map_path(path)
        if not os.path.isfile(map_file):
            raise GenError("%s has no %s beside it (the link writes it with /MAP)"
                           % (os.path.basename(path), os.path.basename(map_file)))
        timestamp, base, self.names = pe.read_map(map_file)
        if (timestamp, base) != (self.image.timestamp, self.image.image_base):
            raise GenError("%s is from another build of %s" % (os.path.basename(map_file), os.path.basename(path)))
        self.starts = sorted(set(self.names.values()))
        self.key = self.image.key
        self.label = "%s build %s" % (os.path.basename(path), self.key)
        self.cs = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)

    def symbol(self, name):
        if name in self.names:
            return self.names[name]
        raise GenError("symbol %s is not in this build" % name)

    def file_offset(self, addr):
        return self.image.file_offset(addr)

    def address(self, offset):
        return self.image.address(offset)

    def function(self, name):
        """[(address, text, size)] from the symbol to the next one."""
        start = self.symbol(name)
        i = bisect.bisect_right(self.starts, start)
        end = self.starts[i] if i < len(self.starts) else start + 0x10000
        off = self.file_offset(start)
        return [(ins.address, ("%s %s" % (ins.mnemonic, ins.op_str)).strip(), ins.size)
                for ins in self.cs.disasm(self.data[off:off + end - start], start)]

    def subst(self, text, values):
        def one(match):
            key = match.group(1)
            if key.startswith("sym:"):
                return "0x%x" % (values[key] if key in values else self.symbol(key[4:]))
            if key not in values:
                raise GenError("nothing named {%s} here" % key)
            return "0x%x" % values[key]
        return re.sub(r"\{([^}]+)\}", one, text)

    def match(self, symbol, pattern, values):
        """[(addresses, sizes, captured numbers)] for each place the run is."""
        listing = self.function(symbol)
        regexes = [re.compile(self.subst(p, values)) for p in pattern]
        hits = []
        for i in range(len(listing) - len(regexes) + 1):
            groups = []
            for rx, (_addr, text, _size) in zip(regexes, listing[i:i + len(regexes)]):
                m = rx.fullmatch(text)
                if not m:
                    break
                groups.extend(int(g, 16) for g in m.groups())
            else:
                run = listing[i:i + len(regexes)]
                hits.append(([a for a, _t, _s in run], [s for _a, _t, s in run], groups))
        return hits

    def cave_space(self):
        """(start, end) file offsets: the padding at the end of .text."""
        text = self.image.section(".text")
        return (text.rawptr + text.vsize + 15) & ~15, text.rawptr + text.rawsize


def load(path, map_file=None):
    return Build(path, map_file)


# ------------------------------------------------------------------ generate

def _form_found(build, form, values):
    local = dict(values)
    codes, datas, notes = [], [], []
    for part in form:
        if isinstance(part, Anchor):
            try:
                hits = build.match(part.symbol, part.pattern, local)
            except GenError:
                return None
            if len(hits) != 1:
                return None
            local["sym:" + part.name] = hits[0][0][part.index]
        elif isinstance(part, Built):
            if build.data.count(part.text) != 1:
                return None
            notes.append(part.why)
        elif isinstance(part, Data):
            try:
                if part.symbol:
                    off = build.file_offset(build.symbol(part.symbol)) + part.offset
                else:
                    needle = bytes.fromhex(part.find)
                    if build.data.count(needle) != 1:
                        return None
                    off = build.data.find(needle) + part.offset
            except (GenError, pe.PeError):
                return None
            if build.data[off:off + len(part.stock) // 2] != bytes.fromhex(part.stock):
                return None
            datas.append((off, part))
        else:
            try:
                hits = build.match(part.symbol, part.pattern, local)
            except GenError:
                return None
            if len(hits) != part.count:
                return None
            codes.append((part, hits))
    return codes, datas, notes, local


def _edit_bytes(build, asm, local, addrs, sizes, first, count, name):
    at = addrs[first]
    room = sum(sizes[first:first + count])
    original = build.data[build.file_offset(at):build.file_offset(at) + room]
    if asm.startswith("imm8 "):
        # the instruction's trailing immediate byte
        code = original[:-1] + bytes([int(asm.split()[1], 0)])
    else:
        code = assemble(build.subst(asm, local), at)
    if len(code) > room:
        raise GenError("%s: the edit is %d bytes for %d replaced" % (name, len(code), room))
    return at, original, code + b"\x90" * (room - len(code))


def generate(build):
    """The x64_patch entry for one build. Raises GenError (SiteMissing when a
    site is not found), having written nothing."""
    chosen = []
    for name, twin, forms in SITES:
        for form in forms:
            found = _form_found(build, form, {})
            if found:
                chosen.append((name, twin, found))
                break
        else:
            raise SiteMissing("%s: none of its %d form(s) is in this build" % (name, len(forms)))

    # caves at the start of .text's padding, each on 16 bytes; their size
    # with every placeholder far away (branches are always 32-bit)
    start, end = build.cave_space()
    sizes = {}
    for _n, _t, (codes, _d, _no, _l) in chosen:
        for part, _hits in codes:
            if part.cave and part.cave not in sizes:
                body = re.sub(r"\{[^}]+\}", "0x7fff0000", CAVES[part.cave])
                sizes[part.cave] = len(assemble(body, 0))
    caves, at = {}, start
    for cave in sorted(sizes):
        if at + sizes[cave] > end:
            raise GenError("there is no room for the caves (%d bytes free)" % (end - start))
        caves[cave] = build.address(at)
        at += (sizes[cave] + 15) & ~15

    groups = []
    written = set()
    for name, twin, (codes, datas, notes, local_values) in chosen:
        group = {"name": name, "twin": list(twin), "parts": []}
        if notes:
            group["built"] = "; ".join(notes)
        for part, hits in codes:
            first, count, asm = part.edit
            for addrs, ins_sizes, numbers in hits:
                local = dict(local_values)
                local.update({"cave:" + k: v for k, v in caves.items()})
                local.update({"at": addrs[first], "next": addrs[first + count - 1] + ins_sizes[first + count - 1],
                              "end": addrs[-1] + ins_sizes[-1]})
                local.update({"@%d" % i: a for i, a in enumerate(addrs)})
                local.update({"g%d" % i: g for i, g in enumerate(numbers)})
                where, original, code = _edit_bytes(build, asm, local, addrs, ins_sizes, first, count, name)
                off = build.file_offset(where)
                group["parts"].append([off, original.hex().upper(), code.hex().upper()])
                if part.cave and part.cave not in written:
                    written.add(part.cave)
                    cave_addr = caves[part.cave]
                    body = assemble(build.subst(CAVES[part.cave], local), cave_addr)
                    coff = build.file_offset(cave_addr)
                    stock = build.data[coff:coff + len(body)]
                    if stock.strip(b"\0") or len(stock) != len(body):
                        raise GenError("the cave for %s is not empty in this build" % part.cave)
                    group["parts"].append([coff, stock.hex().upper(), body.hex().upper()])
        for off, part in datas:
            group["parts"].append([off, part.stock.upper(), part.patched.upper()])
        groups.append(group)

    # .text's virtual size reaches over the caves (its raw size already
    # does): the loader maps a section's bytes up to its virtual size only
    if caves:
        text = build.image.section(".text")
        new_vsize = max(text.vsize, at - text.rawptr)
        groups.append({"name": "text-size", "twin": [], "parts": [
            [text.header_at + 8, struct.pack("<I", text.vsize).hex().upper(),
             struct.pack("<I", new_vsize).hex().upper()]]})

    claimed = sorted((off, off + len(stock) // 2, g["name"]) for g in groups for off, stock, _p in g["parts"])
    for (_a0, a1, n0), (b0, _b1, n1) in zip(claimed, claimed[1:]):
        if a1 > b0:
            raise GenError("%s and %s overlap" % (n0, n1))
    return {
        "platform": build.platform,
        "key": build.key,
        "label": build.label,
        "sha256": hashlib.sha256(build.data).hexdigest(),
        "size": len(build.data),
        "caves": {k: "%#x" % v for k, v in sorted(caves.items())},
        "groups": groups,
    }


def learn(path, map_file=None):
    """The installer's step for a Windows build: work out its patch, check it
    by running the patched code (test_x64_patch.py), and keep it in this PC's
    x64_patch.local.json. Returns (entry, checks passed). Raises GenError
    (SiteMissing when the build moved code the patch relies on), keeping
    nothing."""
    import contextlib
    import io
    import test_x64_patch
    entry = generate(load(path, map_file))
    x64patch.save_local_build(entry)
    test_x64_patch.FAILURES.clear()
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = test_x64_patch.run(path, map_file)
    except Exception as error:     # a crash in the emulated code is a failed check
        code = 1
        out.write("\nfailed: %s\n" % error)
    if code:
        x64patch.remove_local_build(entry["key"])
        failed = [line.strip() for line in out.getvalue().splitlines()
                  if "FAIL" in line or "Not checked" in line or "failed" in line]
        raise GenError("the patched code failed its checks (%s)" % "; ".join(failed[:4]))
    return entry, out.getvalue().count("[ok  ]")


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("build", help="Wow64.exe or WowClient64.exe, with its .map beside it")
    parser.add_argument("--map", help="the .map, when it is not beside the program")
    args = parser.parse_args(argv)
    try:
        entry = generate(load(args.build, args.map))
    except (GenError, pe.PeError, OSError) as error:
        print("Not worked out: %s" % error)
        return 1
    print("%s: %d groups, caves at %s" % (entry["label"], len(entry["groups"]),
                                          ", ".join("%s %s" % kv for kv in entry["caves"].items())))
    for group in entry["groups"]:
        print("  %-14s %s" % (group["name"], group.get("built") or "%d part(s)" % len(group["parts"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
