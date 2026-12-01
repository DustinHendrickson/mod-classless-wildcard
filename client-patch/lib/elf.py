"""Just enough of ELF64 to read the Switch and Android clients' symbols.

A Switch build is WoW.nro, which keeps no symbol names, plus Wow.elf, the same
program with them (wowdecomp's Tools/Switch/build.sh writes both). An Android
build is libwow.so, a shared library whose dynamic symbol table names every
function it has. This reads the symbol tables, loadable segments, sections and
relocations, so gen_arm64_patch.py can find functions by name and
test_arm64_patch.py can load the program the way the system's loader does.
Standard library only.
"""

from __future__ import annotations

import struct

PT_LOAD = 1
SHT_SYMTAB = 2
SHT_RELA = 4
SHT_DYNSYM = 11
STT_OBJECT = 1
STT_FUNC = 2
NT_GNU_BUILD_ID = 3

# the relocations a loader applies to an arm64 shared library
R_AARCH64_ABS64 = 257
R_AARCH64_GLOB_DAT = 1025
R_AARCH64_JUMP_SLOT = 1026
R_AARCH64_RELATIVE = 1027


class ElfError(Exception):
    pass


class Elf:
    def __init__(self, data):
        if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
            raise ElfError("not a 64-bit little-endian ELF file")
        self.data = data
        (self.type, machine, _ver, _entry, phoff, shoff, _flags, _ehsize, phentsize, phnum,
         shentsize, shnum, self.shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", data, 16)
        if machine != 183:
            raise ElfError("not an AArch64 ELF file")
        self.loads = []
        for i in range(phnum):
            ptype, _fl, offset, vaddr, _pa, filesz, memsz, _al = \
                struct.unpack_from("<IIQQQQQQ", data, phoff + i * phentsize)
            if ptype == PT_LOAD:
                self.loads.append((vaddr, memsz, offset, filesz))
        self.sections = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize)
                         for i in range(shnum)]

    def section(self, wanted):
        """(address, file offset, size) of the section named `wanted`, or None."""
        if not self.sections:
            return None
        names = self.sections[self.shstrndx][4]
        for name, _t, _f, addr, offset, size, _l, _i, _a, _e in self.sections:
            end = self.data.index(b"\0", names + name)
            if self.data[names + name:end].decode("ascii", "replace") == wanted:
                return addr, offset, size
        return None

    def _table(self, kind):
        """[(name, st_info, shndx, value, size)] for each entry of the symbol tables of `kind`."""
        out = []
        for _name, stype, _fl, _addr, offset, size, link, _info, _al, entsize in self.sections:
            if stype != kind:
                continue
            stroff = self.sections[link][4]
            for at in range(offset, offset + size, entsize):
                st_name, st_info, _other, shndx, value, sym_size = struct.unpack_from("<IBBHQQ", self.data, at)
                end = self.data.index(b"\0", stroff + st_name)
                out.append((self.data[stroff + st_name:end].decode("ascii", "replace"), st_info, shndx, value,
                            sym_size))
        return out

    def symbols(self, kinds=(SHT_SYMTAB,)):
        """[(address, size, name)] for every function and data symbol the
        program defines, from the tables of `kinds` (the full table by
        default; add SHT_DYNSYM for a stripped library's exports)."""
        out = []
        for kind in kinds:
            for name, st_info, shndx, value, size in self._table(kind):
                if (st_info & 0xF) in (STT_FUNC, STT_OBJECT) and shndx and value:
                    out.append((value, size, name))
        return out

    def relocations(self):
        """[(where, type, symbol name, symbol value or None, addend)] from
        every RELA section, the symbol read from the dynamic table (None for
        a symbol another library defines)."""
        dynamic = self._table(SHT_DYNSYM)
        out = []
        for _name, stype, _fl, _addr, offset, size, _link, _info, _al, entsize in self.sections:
            if stype != SHT_RELA:
                continue
            for at in range(offset, offset + size, entsize):
                where, info, addend = struct.unpack_from("<QQq", self.data, at)
                index = info >> 32
                name, value = None, None
                if index and index < len(dynamic):
                    name, _st_info, shndx, sym_value, _size = dynamic[index]
                    value = sym_value if shndx else None
                out.append((where, info & 0xFFFFFFFF, name, value, addend))
        return out

    def plt_stubs(self):
        """{symbol name: (its PLT stub's address, the GOT slot the stub
        reads)}. lld lays the PLT out as a 32-byte header and then one 16-byte
        stub per .rela.plt entry, in that table's order."""
        plt = self.section(".plt")
        rela = self.section(".rela.plt")
        if not plt or not rela:
            return {}
        dynamic = self._table(SHT_DYNSYM)
        out = {}
        for i, at in enumerate(range(rela[1], rela[1] + rela[2], 24)):
            where, info, _addend = struct.unpack_from("<QQq", self.data, at)
            if info & 0xFFFFFFFF == R_AARCH64_JUMP_SLOT and (info >> 32) < len(dynamic):
                out.setdefault(dynamic[info >> 32][0], (plt[0] + 32 + 16 * i, where))
        return out

    def build_id(self):
        """The GNU build id, as hex, or None."""
        for _name, stype, _fl, _addr, offset, size, _l, _i, _al, _e in self.sections:
            if stype != 7:          # SHT_NOTE
                continue
            at = offset
            while at + 12 <= offset + size:
                namesz, descsz, ntype = struct.unpack_from("<III", self.data, at)
                desc = at + 12 + ((namesz + 3) & ~3)
                if ntype == NT_GNU_BUILD_ID:
                    return self.data[desc:desc + descsz].hex()
                at = desc + ((descsz + 3) & ~3)
        return None
