"""Runs a Windows x64 client's patched code on the CPU, from the build's own bytes.

    python3 test_x64_patch.py "B:/code/dustins-client/bin/Win/Wow64.exe"

gen_x64_patch.py works out which bytes to change in a dustins-client Windows
build (Wow64.exe or WowClient64.exe, with the .map beside it); this maps the
program in unicorn twice, stock and patched, calls the functions each group
changes (calls out of them are stubbed) and checks the patched build does what
the Wow.exe patch does and the stock one does not. Every whole function run
must also hand the callee-saved registers back as it found them: a cave that
jumps into code written for another path can break that while the answer
still looks right. Run it on every build the installer works out
(gen_x64_patch.learn does).

Functions and globals are found by their names in the build's map; what the
compiler laid out differently from the arm64 builds (a few class offsets) is
read out of the instructions that use it.

Needs unicorn, capstone and keystone-engine, and a build x64_patch.local.json
holds (gen_x64_patch.learn writes it).
"""

from __future__ import annotations

import os
import re
import struct
import sys

from unicorn import Uc, UC_ARCH_X86, UC_MODE_64, UC_HOOK_CODE, UcError
from unicorn import x86_const as X

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import pe, x64patch  # noqa: E402
import gen_x64_patch  # noqa: E402
from gen_x64_patch import GenError  # noqa: E402

FAILURES = []
HEAP, STACK, RETURN, FAKE, EXTERN = 0x300000000, 0x310000000, 0x320000000, 0x330000000, 0x340000000
REG = {name: getattr(X, "UC_X86_REG_" + name.upper()) for name in
       ("rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rbp", "rsp", "r8", "r9", "r10", "r11", "r12", "r13", "r14",
        "r15", "rip", "eax", "ecx", "edx", "r8d", "xmm1")}
CALLEE_SAVED = ("rbx", "rbp", "rdi", "rsi", "r12", "r13", "r14", "r15")
ARGS = ("rcx", "rdx", "r8", "r9")
# a register's 64-bit name from any of its names (eax, r14d, r12b ...)
_WIDE = {"eax": "rax", "ebx": "rbx", "ecx": "rcx", "edx": "rdx", "esi": "rsi", "edi": "rdi", "ebp": "rbp",
         "al": "rax", "bl": "rbx", "cl": "rcx", "dl": "rdx", "sil": "rsi", "dil": "rdi", "bpl": "rbp"}


def wide(name):
    name = _WIDE.get(name, name)
    return re.sub(r"^(r\d+)[dwb]$", r"\1", name)


def check(label, ok, detail=""):
    print("  [%s] %s%s" % ("ok  " if ok else "FAIL", label, (" -- " + detail) if detail else ""))
    if not ok:
        FAILURES.append(label)


class Emu:
    """The program mapped at its own addresses, a heap, a stack, and stubs:
    {address: function(emu) -> rax or None} that return to the caller."""

    def __init__(self, data, code):
        self.mu = Uc(UC_ARCH_X86, UC_MODE_64)
        image = pe.Pe(data)
        top = (max(s.rva + max(s.vsize, s.rawsize) for s in image.sections) + 0xFFF) & ~0xFFF
        self.mu.mem_map(image.image_base, top)
        self.mu.mem_write(image.image_base, data[:0x1000])
        for s in image.sections:
            self.mu.mem_write(image.image_base + s.rva, data[s.rawptr:s.rawptr + s.rawsize])
        for where in (HEAP, STACK, RETURN, FAKE, EXTERN):
            self.mu.mem_map(where, 0x100000 if where in (HEAP, STACK) else 0x1000)
        # every imported function answers 0
        for slot in image.import_slots():
            self.mu.mem_write(slot, struct.pack("<Q", EXTERN))
        self.heap = HEAP
        self.stubs = {EXTERN: ("an imported function", None)}
        self.calls = []
        self.mu.hook_add(UC_HOOK_CODE, self._hook)

    def alloc(self, size, fill=b""):
        at = self.heap
        self.heap += (size + 0xF) & ~0xF
        if fill:
            self.mu.mem_write(at, fill)
        return at

    def w(self, addr, fmt, *values):
        self.mu.mem_write(addr, struct.pack("<" + fmt, *values))

    def r(self, addr, fmt):
        return struct.unpack("<" + fmt, bytes(self.mu.mem_read(addr, struct.calcsize("<" + fmt))))

    def reg(self, name):
        return self.mu.reg_read(REG[name])

    def _hook(self, mu, address, size, _):
        if address in self.stubs:
            name, fn = self.stubs[address]
            self.calls.append((name, [self.reg(a) for a in ARGS]))
            value = fn(self) if fn else 0
            if value is not None:
                mu.reg_write(REG["rax"], value & 0xFFFFFFFFFFFFFFFF)
            rsp = mu.reg_read(REG["rsp"])
            mu.reg_write(REG["rip"], struct.unpack("<Q", bytes(mu.mem_read(rsp, 8)))[0])
            mu.reg_write(REG["rsp"], rsp + 8)
        elif address in self.stops:
            self.stopped = address
            mu.emu_stop()

    def stub(self, addr, name, fn=None):
        self.stubs[addr] = (name, fn)

    def run(self, start, regs=None, stops=(), stack_args=(), limit=20000):
        """Run from `start` until a stop address or the return. Returns the
        stop address, or RETURN; a run to the return also checks the
        callee-saved registers came back."""
        self.stops = set(stops) | {RETURN}
        self.stopped = None
        saved = {}
        for i, name in enumerate(CALLEE_SAVED):
            saved[name] = 0x5A5A0000 + i
            self.mu.reg_write(REG[name], saved[name])
        for name, value in (regs or {}).items():
            self.mu.reg_write(REG[name], value & 0xFFFFFFFFFFFFFFFF)
            saved.pop(wide(name), None)
        rsp = STACK + 0xF0000 - 8
        self.w(rsp, "Q", RETURN)
        for i, value in enumerate(stack_args):
            self.w(rsp + 0x28 + 8 * i, "Q", value)
        self.mu.reg_write(REG["rsp"], rsp)
        try:
            self.mu.emu_start(start, 0, count=limit)
        except UcError as error:
            raise RuntimeError("emulation failed at %#x: %s" % (self.reg("rip"), error))
        if self.stopped == RETURN:
            broken = [n for n, v in saved.items() if self.reg(n) != v]
            self.broken = broken
        else:
            self.broken = []
        return self.stopped


def build_pair(path):
    data = open(path, "rb").read()
    stock, build = x64patch.patched_bytes(data, patched=False)
    patched, _ = x64patch.patched_bytes(data, patched=True)
    return stock, patched, build


def listing(stock, path, map_file):
    """gen_x64_patch.py's view of the stock bytes."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, os.path.basename(path))
        with open(copy, "wb") as handle:
            handle.write(stock)
        return gen_x64_patch.Build(copy, map_file or pe.map_path(path))


def found(code, symbol, pattern):
    hits = code.match(symbol, pattern, {})
    if len(hits) != 1:
        raise GenError("%s: the instructions the test reads are there %d time(s), expected 1" % (symbol, len(hits)))
    return hits[0]


def first_after(code, symbol, addr, regex):
    for at, text, _size in code.function(symbol):
        m = re.fullmatch(regex, text) if at >= addr else None
        if m:
            return at, [int(g, 16) for g in m.groups()]
    raise GenError("%s: nothing after %#x is %s" % (symbol, addr, regex))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    map_file = sys.argv[sys.argv.index("--map") + 1] if "--map" in sys.argv else None
    args = [a for a in args if a != map_file]
    path = args[0] if args else r"B:\code\dustins-client\bin\Win\Wow64.exe"
    try:
        return run(path, map_file)
    except GenError as error:
        print("\nNot checked: %s" % error)
        return 1


def run(path, map_file=None):
    stock, patched, build = build_pair(path)
    code = listing(stock, path, map_file)
    sym = code.symbol
    print("build: %s %s" % (build["label"], build["key"]))

    def emu(which):
        return Emu(patched if which else stock, code)

    def group(name):
        return next(g for g in build["groups"] if g["name"] == name)

    def label(which):
        return "patched" if which else "stock"

    def whole(e, what):
        check("%s keeps the callee-saved registers" % what, not e.broken, ", ".join(e.broken))

    def unit(e, cls=2, display=0, flags2=0x08, petnumber=0, createdby=0):
        data = e.alloc(0x200)
        e.w(data + 0x45, "B", cls)
        e.w(data + 0x47, "B", display)
        e.w(data + 0xD9, "B", flags2)
        e.w(data + 0x114, "I", petnumber)
        e.w(data + 0x28, "Q", createdby)
        obj = e.alloc(0x2000)
        e.w(obj + 0x160, "Q", data)
        return obj, data

    active_player = sym("?ClntObjMgrGetActivePlayer@@YA?AUWOWGUID@@XZ")
    object_ptr = next(a for n, a in code.names.items() if n.startswith("?ClntObjMgrObjectPtr@@YAPEAVCGObject_C@@"))

    # --- combo points: GetComboPoints("player") ----------------------------
    print("\n== combo points")
    fn = sym(gen_x64_patch.COMBO)
    for which in (0, 1):
        for cls in (2, 4, 11, 1):
            e = emu(which)
            player, _ = unit(e, cls=cls)
            guids = iter([0x1234, 0x9999])
            pushed = []
            e.stub(sym("lua_isstring"), "lua_isstring", lambda e: 1)
            e.stub(sym("lua_tolstring"), "lua_tolstring", lambda e: 0)
            e.stub(sym("?Script_GetGUIDFromToken@@YA_NPEBDAEAUWOWGUID@@_N@Z"), "GetGUIDFromToken",
                   lambda e: e.w(e.reg("rdx"), "Q", next(guids)) or 1)
            e.stub(active_player, "GetActivePlayer", lambda e: 0x1234)
            e.stub(object_ptr, "ObjectPtr", lambda e, p=player: p)
            e.stub(sym("?GetComboPoints@CGGameUI@@SAEUWOWGUID@@@Z"), "CGGameUI::GetComboPoints", lambda e: 3)
            e.stub(sym("lua_pushnumber"), "lua_pushnumber",
                   lambda e: pushed.append(struct.unpack("<d", struct.pack("<Q", e.reg("xmm1") & (2 ** 64 - 1)))[0])
                   or 0)
            e.run(fn, {"rcx": e.alloc(16)})
            want = 3.0 if which or cls in (4, 11) else 0.0
            check("%s, class %d: GetComboPoints answers %s" % (label(which), cls, want), pushed == [want],
                  str(pushed))
        whole(e, "%s GetComboPoints" % label(which))

    # --- regen and runes: CGUnit_C::DoPowerRegen -----------------------------
    print("\n== regeneration and runes")
    fn = sym(gen_x64_patch.REGEN)
    _a, _s, (dead_slot,) = found(code, gen_x64_patch.REGEN, [r"call qword ptr \[rax \+ " + gen_x64_patch.HEX + r"\]"])
    # the runes' ready mask, read right after the rune site: one rune spent
    addrs, sizes, (_skip, disp) = found(code, gen_x64_patch.REGEN, [
        r"cmp \w+, 6$", r"jne " + gen_x64_patch.HEX, r"mov esi, dword ptr \[rip \+ " + gen_x64_patch.HEX + r"\]"])
    ready_mask = addrs[2] + sizes[2] + disp
    for which in (0, 1):
        e = emu(which)
        e.w(ready_mask, "I", 0xFE)
        obj, data = unit(e, cls=2, display=0)
        vtable = e.alloc(0x400)
        e.w(vtable + dead_slot, "Q", FAKE)                  # IsDeadOrGhost
        e.w(obj, "Q", vtable)
        objdesc = e.alloc(16)
        e.w(objdesc, "Q", 0x1234)
        e.w(obj + 0x10, "Q", objdesc)
        e.stub(FAKE, "IsDeadOrGhost", lambda e: 0)
        e.stub(sym("?DoPowerRegen@CGUnit_C@@QEAAXW4POWER_TYPE@@I@Z"), "DoPowerRegen(type)")
        e.stub(active_player, "GetActivePlayer", lambda e: 0x1234)
        e.stub(sym("?GetRuneRechargeTime@CGRuneInfo@@SAIH@Z"), "GetRuneRechargeTime", lambda e: 0)
        e.stub(sym("?SetPredictedRunes@CGRuneInfo@@SAXEEPEBE@Z"), "SetPredictedRunes")
        e.run(fn, {"rcx": obj, "rdx": 50})
        regen = [args[1] & 0xFFFFFFFF for name, args in e.calls if name == "DoPowerRegen(type)"]
        runes = [[a & 0xFF for a in args[:2]] for name, args in e.calls if name == "SetPredictedRunes"]
        check("%s: a Hero on a mana bar regenerates %s" % (label(which), "mana and energy" if which else "mana only"),
              regen == ([0, 3] if which else [0]), str(regen))
        check("%s: a spent rune %s back on a mana bar" % (label(which), "comes" if which else "does not come"),
              (runes == [[0xFE, 0xFF]]) if which else not runes, str(runes))
        whole(e, "%s DoPowerRegen" % label(which))

    # --- hunter pets: CanGainXP, GetPetPersonality ---------------------------
    print("\n== hunter pets")
    db = sym("?g_petPersonalityDB@@3V?$WowClientDB@VPetPersonalityRec@@@@A")
    for which in (0, 1):
        for owner_cls, pet_power, want_stock, want_patched in ((3, 2, 1, 1), (2, 2, 0, 1), (2, 0, 0, 0), (3, 0, 1, 0)):
            e = emu(which)
            owner, _ = unit(e, cls=owner_cls)
            pet, _ = unit(e, display=pet_power, petnumber=7, createdby=0x55)
            e.stub(object_ptr, "ObjectPtr", lambda e, o=owner: o)
            e.run(sym(gen_x64_patch.CAN_GAIN_XP), {"rcx": pet})
            got = e.reg("rax") & 0xFF
            want = want_patched if which else want_stock
            check("%s CanGainXP: owner class %d, pet power %d -> %d" % (label(which), owner_cls, pet_power, want),
                  got == want, str(got))
            whole(e, "%s CanGainXP" % label(which))
            record = e.alloc(16)
            rows = e.alloc(8)
            e.w(rows, "Q", record)
            e.w(db + 0x10, "ii", 1, 1)
            e.w(db + 0x30, "Q", rows)
            e.run(sym(gen_x64_patch.PERSONALITY), {"rcx": pet})
            got = e.reg("rax")
            check("%s GetPetPersonality: owner class %d, pet power %d -> %s"
                  % (label(which), owner_cls, pet_power, "a row" if want else "none"),
                  (got == record) == bool(want), "%#x" % got)
            whole(e, "%s GetPetPersonality" % label(which))

    # --- totems: CGBag_C::FindTotemCategory(category, flags) -----------------
    print("\n== the totem tool")
    db = sym("?g_totemCategoryDB@@3V?$WowClientDB@VTotemCategoryRec@@@@A")
    for which in (0, 1):
        for cat, ctype, want_patched in ((2, 2, 1), (21, 2, 1), (7, 1, 0), (40, None, 0)):
            e = emu(which)
            rows = e.alloc(64 * 8)
            for c, t in ((2, 2), (21, 2), (7, 1)):
                rec = e.alloc(0x20)
                e.w(rec + 0x10, "ii", t, 1 << c)
                e.w(rows + (c - 1) * 8, "Q", rec)
            e.w(db + 0x10, "ii", 30, 1)                     # max id, min id
            e.w(db + 0x30, "Q", rows)
            e.stub(sym(gen_x64_patch.TOTEM_SEARCH), "search the bags", lambda e: 0)
            e.run(sym(gen_x64_patch.TOTEM), {"rcx": e.alloc(16), "rdx": cat, "r8": 0})
            got = e.reg("rax") & 0xFF
            want = want_patched if which else 0
            check("%s: category %d (type %s) reads as %s with empty bags"
                  % (label(which), cat, ctype, "carried" if want else "missing"), got == want, str(got))
            whole(e, "%s FindTotemCategory" % label(which))

    # --- reagents: Spell_C_HasNoReagentCost ----------------------------------
    print("\n== reagent waivers")
    symbol = gen_x64_patch.REAGENT
    class_set = sym("?s_spellClassSet@@3HA")
    _a, _s, (pdata_at,) = found(code, symbol, [r"mov rax, qword ptr \[r9 \+ " + gen_x64_patch.HEX + r"\]"])
    for which in (0, 1):
        for family, want_patched in ((5, 1), (10, 1), (0, 0)):
            e = emu(which)
            player, data = unit(e)
            e.w(data + 0xD4, "I", 0)
            pdata = e.alloc(0x1300)
            e.w(player + pdata_at, "Q", pdata)
            e.w(pdata + 0x1224, "III", 0x40, 0, 0)
            spell = e.alloc(0x300)
            e.w(spell + 0x250, "IIII", family, 0x40, 0, 0)
            e.w(class_set, "I", 10)                         # the Paladin's family
            e.run(sym(symbol), {"rcx": player, "rdx": spell})
            got = e.reg("rax") & 0xFF
            want = want_patched if which else int(family == 10)
            check("%s: a no-reagent aura on a family %d spell -> %d" % (label(which), family, want), got == want,
                  str(got))
            whole(e, "%s HasNoReagentCost" % label(which))

    # --- the relic slot: CGItem_C::CanGoInSlot, slot 17 -----------------------
    print("\n== the ranged slot")
    relic = next(form[0] for name, _t, forms in gen_x64_patch.SITES if name == "relic" for form in forms)
    addrs, sizes, (refused,) = found(code, relic.symbol, relic.pattern)
    cmp_text = next(t for a, t, _s in code.function(relic.symbol) if a == addrs[2])
    left, right = re.fullmatch(r"cmp (\w+), (\w+)", cmp_text).groups()
    leave, (exit_to,) = first_after(code, relic.symbol, addrs[-1] + sizes[-1], r"jmp " + gen_x64_patch.HEX)
    for which in (0, 1):
        for inv, bypass, want_stock, want_patched in ((28, 0, 0, 1), (15, 0, 1, 1), (28, 1, 1, 1), (5, 0, 0, 0)):
            e = emu(which)
            # cmp <bypass>, <the slot test>: the bypass flag is the left one
            stop = e.run(addrs[0], {"rax": inv, wide(right): 0, wide(left): bypass}, stops=(refused, exit_to))
            got = 0 if stop == refused else e.reg("rax") & 1
            want = want_patched if which else want_stock
            check("%s: inventory type %d, relic flag %d -> %d" % (label(which), inv, bypass, want), got == want,
                  "stopped %#x, eax %d" % (stop or 0, got))

    # --- feral attack power: the class tests ---------------------------------
    print("\n== feral attack power")
    for group_name, symbol in (("feral-dps", gen_x64_patch.DPS), ("feral-scaling", gen_x64_patch.SCALING),
                               ("feral-line", gen_x64_patch.FERAL_LINE)):
        for off, _s, _p in group(group_name)["parts"]:
            site = code.address(off)
            text = next(t for a, t, _s in code.function(symbol) if a == site)
            data_reg = re.match(r"cmp byte ptr \[(\w+) \+ 0x45\]", text).group(1)
            branch, (target,) = first_after(code, symbol, site + 1, r"jne " + gen_x64_patch.HEX)
            fall = branch + next(s for a, _t, s in code.function(symbol) if a == branch)
            for which in (0, 1):
                for cls in (2, 11):
                    e = emu(which)
                    _player, data = unit(e, cls=cls)
                    stop = e.run(site, {data_reg: data}, stops=(target, fall))
                    want = cls == (2 if which else 11)
                    check("%s %s at %#x, class %d: feral line %s" % (label(which), group_name, site, cls,
                          "shown" if want else "hidden"), (stop == fall) == want)

    # --- power sync: UnitPowerUpdateHandler ----------------------------------
    print("\n== power sync")
    fn = sym(gen_x64_patch.POWER)
    _a, _s, (predicted_at,) = found(code, gen_x64_patch.POWER,
                                [r"mov eax, dword ptr \[rsi \+ rdx\*4 \+ " + gen_x64_patch.HEX + r"\]"])
    MANA, RAGE, ENERGY, RUNIC, HEALTH = 0, 1, 3, 6, -2
    for which in (0, 1):
        for what, ptype, server, predicted, bar, take_stock, take_patched in (
                ("a higher value lands", RAGE, 500, 200, MANA, 1, 1),
                ("rage off the bar takes a lower value", RAGE, 0, 400, MANA, 0, 1),
                ("runic power off the bar takes a lower value", RUNIC, 100, 800, ENERGY, 0, 1),
                ("the bar's own pool keeps its prediction", MANA, 900, 1000, MANA, 0, 0),
                ("an equal value on the bar is kept", ENERGY, 60, 60, ENERGY, 0, 0),
                ("health keeps its prediction", HEALTH, 100, 200, MANA, 0, 0)):
            e = emu(which)
            obj, data = unit(e, display=bar)
            if ptype == HEALTH:
                e.w(data + 0x48, "i", server)
            else:
                e.w(data + 0x4C + 4 * ptype, "i", server)
            e.w(obj + predicted_at + 4 * ptype, "i", predicted)
            cvar = e.alloc(0x60)
            e.w(cvar + 0x54, "I", 1)
            e.w(sym("?g_predictedPowerCVar@@3PEAUCVar@@EA"), "Q", cvar)
            e.stub(object_ptr, "ObjectPtr", lambda e, o=obj: o)
            e.stub(active_player, "GetActivePlayer", lambda e: 0x1234)
            e.stub(sym("?GetPet@CGPetInfo@@SA?AUWOWGUID@@I@Z"), "GetPet", lambda e: 0)
            e.stub(sym("?SetPredictedPower@CGUnit_C@@QEAAXW4POWER_TYPE@@H@Z"), "SetPredictedPower")
            e.run(fn, {"rcx": 0x1234, "rdx": (0x4C + 4 * ptype) & 0xFFFFFFFF})
            took = any(n == "SetPredictedPower" for n, _a in e.calls)
            want = take_patched if which else take_stock
            check("%s: %s" % (label(which), what), took == bool(want), "took" if took else "kept")
            whole(e, "%s UnitPowerUpdateHandler (%s)" % (label(which), what))

    # --- the Face arrows: colour count and fit --------------------------------
    print("\n== the Face arrows")
    fills = gen_x64_patch.FILL_FIRST_ID
    count_site = code.address(group("face-arrow")["parts"][0][0])
    for ids, want_patched in (([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, fills, fills + 1], 10),
                              ([1, 2, 3, 4, 5, 6, 7, 8, 9, None, fills, fills + 1], 9),
                              ([fills, fills + 1], 0), ([1, 2, 3], 3)):
        for which in (0, 1):
            e = emu(which)
            lookup = e.alloc(0x50 * 4)
            colors = e.alloc(8 * len(ids))
            for i, rid in enumerate(ids):
                if rid is not None:
                    rec = e.alloc(0x30)
                    e.w(rec, "I", rid)
                    e.w(colors + 8 * i, "Q", rec)
            facelist = e.alloc(16 * 2)
            e.w(facelist + 16, "iiQ", len(ids), 0, colors)
            race, sex = 1, 0
            e.w(lookup + 0x50 * (race * 2 + sex) + 16 * 1, "iiQ", 2, 0, facelist)
            # the count the arrow's call reaches: the cave when patched
            callee = sym(gen_x64_patch.NUM_COLORS)
            if which:
                rel = struct.unpack_from("<i", patched, code.file_offset(count_site) + 1)[0]
                callee = count_site + 5 + rel
            e.run(callee, {"rcx": lookup, "rdx": race, "r8": sex, "r9": 1}, stack_args=(1,))
            got = e.reg("rax") & 0xFFFFFFFF
            want = want_patched if which else len(ids)
            check("%s: %d colours (%s) count as %d" % (label(which), len(ids),
                  "copies at the top" if fills in ids else "none copied", want), got == want, str(got))
            whole(e, "%s colour count" % label(which))
    fits = code.address(group("face-arrow")["parts"][3][0])
    for rid, flags, want in ((12, 0x3, 0x3), (fills + 4, 0x3, 0)):
        e = emu(1)
        rec = e.alloc(0x30)
        e.w(rec, "I", rid)
        e.w(rec + 0x28, "I", flags)
        rel = struct.unpack_from("<i", patched, code.file_offset(fits) + 1)[0]
        e.run(fits + 5 + rel, {"r12": rec})
        check("patched: row %d hands the skin check flags %#x" % (rid, want), e.reg("rcx") & 0xFFFFFFFF == want,
              "%#x" % (e.reg("rcx") & 0xFFFFFFFF))

    # --- the Death Knight eye glow ---------------------------------------------
    print("\n== eye glow")
    site = code.address(group("glow")["parts"][0][0])
    run_ = [(a, t, s) for a, t, s in code.function("?GeosRenderPrep@CCharacterComponent@@QEAAXXZ") if a >= site][:3]
    record_reg = re.match(r"test byte ptr \[(\w+) \+ 0x28\]", run_[0][1]).group(1)
    glow_reg, one_reg = re.match(r"cmovne (\w+), (\w+)", run_[2][1]).groups()
    after = run_[2][0] + run_[2][2]
    for which in (0, 1):
        for flags, glow_stock, glow_patched in ((0x4, 1, 1), (0x10, 0, 1), (0x14, 1, 1), (0x1, 0, 0)):
            e = emu(which)
            rec = e.alloc(0x30)
            e.w(rec + 0x28, "I", flags)
            e.run(site, {record_reg: rec, wide(glow_reg): 0, wide(one_reg): 1}, stops=(after,))
            glow = bool(e.reg(wide(glow_reg)) & 1)
            want = glow_patched if which else glow_stock
            check("%s: face flags %#x %s" % (label(which), flags, "glow" if want else "do not glow"),
                  glow == bool(want))

    # --- interface signatures: FrameXML_CheckSignature -------------------------
    print("\n== interface signatures")
    fn = sym(gen_x64_patch.SIG)
    built = not group("signature")["parts"]
    for which in (0, 1):
        for case, read, size in (("no .sig file", 0, 0), ("a .sig of the wrong size", 1, 0x113)):
            e = emu(which)
            digest = e.alloc(16)
            sigdata = e.alloc(0x200)

            def readfile(e, read=read, size=size, sigdata=sigdata):
                e.w(e.reg("r8"), "Q", sigdata)
                e.w(e.reg("r9"), "I", size)
                return read
            e.stub(sym("?SStrPrintf@@YA_KPEAD_KPEBDZZ"), "SStrPrintf")
            e.stub(sym(gen_x64_patch.READ_FILE), "SFile::ReadFile", readfile)
            e.stub(sym(gen_x64_patch.UNLOAD), "SFile::Unload")
            e.stub(sym(gen_x64_patch.MD5_INIT), "MD5Init")
            e.stub(sym("?ProcessFileForMakeSign@@YAHPEAUMD5_CTX@@PEBD1@Z"), "ProcessFileForMakeSign")
            e.stub(sym("?MD5Final@@YAXQEAEPEAUMD5_CTX@@@Z"), "MD5Final")
            e.stub(sym("memcmp"), "memcmp", lambda e: 1)        # the digests differ
            e.run(fn, {"rcx": e.alloc(64), "rdx": 0, "r8": e.alloc(256), "r9": digest})
            names = [n for n, _a in e.calls]
            got = e.reg("rax") & 0xFFFFFFFF
            valid = which or built
            want = 3 if valid else (0 if not read else 1)
            digested = "MD5Init" in names and "ProcessFileForMakeSign" in names and "MD5Final" in names
            check("%s, %s: answers %d%s" % (label(which), case, want, " and still computes the digest" if valid
                                             else ""), got == want and (digested or not valid), "%d %s" % (got, names))
            whole(e, "%s FrameXML_CheckSignature (%s)" % (label(which), case))

    # --- the caves are inside .text as the loader maps it -----------------------
    print("\n== the caves")
    text = pe.Pe(patched).section(".text")
    base = pe.Pe(patched).image_base
    for name, where in sorted(build.get("caves", {}).items()):
        start = int(where, 16)
        part = next(p for g in build["groups"] for p in g["parts"] if code.address(p[0]) == start)
        end = start + len(part[2]) // 2
        check("patched: the %s cave (%#x-%#x) is inside .text's virtual size" % (name, start, end),
              base + text.rva <= start and end <= base + text.rva + text.vsize)
    stock_text = pe.Pe(stock).section(".text")
    check("stock: the caves are past .text's virtual size (its padding)",
          all(int(w, 16) >= base + stock_text.rva + stock_text.vsize for w in build.get("caves", {}).values()))

    print()
    if FAILURES:
        print("%d check(s) FAILED" % len(FAILURES))
        return 1
    print("all x64 patch checks pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
