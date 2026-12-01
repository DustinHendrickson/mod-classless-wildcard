"""The Android client: the game library inside the realm's APK.

wowdecomp's Android build is an APK whose game is one shared library,
lib/arm64-v8a/libwow.so: the same arm64 program as the Mac app and the Switch
NRO, made by the NDK's clang. It gets the same changes, from arm64_patch.json
(lib/armpatch.py), and is then put back into a copy of the APK, which is
signed again with a key of this PC's own (lib/apksign.py), as a patched Mac
app is signed again.

Two things differ from the other builds. The library exports every function,
so its dynamic symbol table names them all and no separate symbols file is
needed. And its code segment has no free bytes for the patch's caves: the file
goes straight on into the next segment's data. grow() makes the room. It puts
one page of zeros after the code segment's bytes and moves every later file
offset along by that page; the code segment then reaches to the end of its
last page in memory, which the loader already maps executable and which the
next segment's first page never shares. No address changes, so nothing that
refers to one does either (code, symbols, relocations, the dynamic section);
only file offsets in the headers move. The patch's offsets are into the grown
file, and arm64_patch.json says how much it grows ("grow").

Standard library only.
"""

from __future__ import annotations

import os
import struct
import zipfile

from . import elf

LIB_PATH = "lib/arm64-v8a/libwow.so"
PT_LOAD = 1
PT_TLS = 7
PF_X = 1


class AndroidError(Exception):
    pass


def is_library(data) -> bool:
    """A 64-bit arm64 shared library (ELF type 3, machine 183)."""
    return (len(data) > 0x40 and data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1
            and struct.unpack_from("<HH", data, 16) == (3, 183))


def build_id(data):
    """The library's GNU build id, as hex, or None."""
    try:
        return elf.Elf(data).build_id()
    except elf.ElfError:
        return None


def _program_headers(data):
    phoff = struct.unpack_from("<Q", data, 0x20)[0]
    phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
    for i in range(phnum):
        at = phoff + i * phentsize
        yield at, struct.unpack_from("<IIQQQQQQ", data, at)


def grow(data):
    """(the grown library, the file offset where the cave room starts, how
    many bytes of room there are, how far later offsets moved). Raises
    AndroidError for a library laid out in a way this doesn't handle."""
    if not is_library(data):
        raise AndroidError("not an arm64 shared library")
    loads = [(at, h) for at, h in _program_headers(data) if h[0] == PT_LOAD]
    code = [(at, h) for at, h in loads if h[1] & PF_X]
    if len(code) != 1:
        raise AndroidError("expected one executable segment, found %d" % len(code))
    code_at, (_t, _f, c_off, c_vaddr, _p, c_filesz, c_memsz, c_align) = code[0]
    if c_filesz != c_memsz:
        raise AndroidError("the code segment has bytes that are not in the file")
    align = max(c_align, 0x1000)
    point = c_off + c_filesz
    end = c_vaddr + c_memsz
    later = [h for _at, h in loads if h[3] > c_vaddr]
    if not later:
        raise AndroidError("nothing follows the code segment")
    next_vaddr = min(h[3] for h in later)
    # up to the end of the code segment's last page, which the next segment's
    # first page must not be
    room = ((end + align - 1) & ~(align - 1)) - end
    if end + room > (next_vaddr & ~(align - 1)):
        raise AndroidError("the next segment shares the code segment's last page")
    if room < 0x100:
        raise AndroidError("only %d bytes of the code segment's last page are free" % room)
    shift = align
    out = bytearray(data)
    for at, (ptype, _fl, p_off, _v, _p, p_filesz, p_memsz, _al) in _program_headers(data):
        if at == code_at:
            struct.pack_into("<QQ", out, at + 32, p_filesz + room, p_memsz + room)
        elif p_off >= point and (p_filesz or ptype == PT_TLS):
            struct.pack_into("<Q", out, at + 8, p_off + shift)
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
    for i in range(shnum):
        at = shoff + i * shentsize
        sh_offset = struct.unpack_from("<Q", data, at + 24)[0]
        if sh_offset >= point:
            struct.pack_into("<Q", out, at + 24, sh_offset + shift)
    if shoff >= point:
        struct.pack_into("<Q", out, 0x28, shoff + shift)
    return bytes(out[:point]) + bytes(shift) + bytes(out[point:]), point, room, shift


def read_library(apk_path):
    """The bytes of libwow.so in an APK. Raises AndroidError when it has none."""
    try:
        with zipfile.ZipFile(apk_path) as apk:
            return apk.read(LIB_PATH)
    except KeyError:
        raise AndroidError("%s has no %s" % (os.path.basename(apk_path), LIB_PATH))
    except (OSError, zipfile.BadZipFile) as error:
        raise AndroidError("%s could not be read (%s)" % (os.path.basename(apk_path), error))


def is_game_apk(path) -> bool:
    """An APK with the game library in it."""
    try:
        with zipfile.ZipFile(path) as apk:
            return LIB_PATH in apk.namelist()
    except (OSError, zipfile.BadZipFile):
        return False
