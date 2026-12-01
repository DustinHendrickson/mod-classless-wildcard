"""Just enough of a 64-bit Windows program (PE32+) and its linker map to patch it.

dustins-client's Windows build is Wow64.exe (and WowClient64.exe, the same
client with a crash logger), built by each player from source with MSVC. The
link writes a .map beside each program (/MAP): every function's and global's
decorated name and address. This reads the program's sections and the map, so
gen_x64_patch.py can find functions by name, and checks the map belongs to the
program (the timestamp the linker wrote in both). Standard library only.
"""

from __future__ import annotations

import os
import re
import struct

IMAGE_FILE_MACHINE_AMD64 = 0x8664


class PeError(Exception):
    pass


def is_pe64(data) -> bool:
    if len(data) < 0x40 or data[:2] != b"MZ":
        return False
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    return (pe + 26 <= len(data) and data[pe:pe + 4] == b"PE\0\0"
            and struct.unpack_from("<H", data, pe + 4)[0] == IMAGE_FILE_MACHINE_AMD64)


class Section:
    def __init__(self, name, rva, vsize, rawptr, rawsize, characteristics, header_at):
        self.name, self.rva, self.vsize = name, rva, vsize
        self.rawptr, self.rawsize = rawptr, rawsize
        self.characteristics = characteristics
        self.header_at = header_at          # file offset of the section header


class Pe:
    def __init__(self, data):
        if not is_pe64(data):
            raise PeError("not a 64-bit Windows program")
        self.data = data
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        nsections, self.timestamp = struct.unpack_from("<HI", data, pe + 6)
        opt_size = struct.unpack_from("<H", data, pe + 20)[0]
        opt = pe + 24
        if struct.unpack_from("<H", data, opt)[0] != 0x20B:
            raise PeError("not a PE32+ program")
        self.image_base = struct.unpack_from("<Q", data, opt + 24)[0]
        self.section_alignment, self.file_alignment = struct.unpack_from("<II", data, opt + 32)
        self.size_of_image = struct.unpack_from("<I", data, opt + 56)[0]
        self.data_directories = [struct.unpack_from("<II", data, opt + 112 + 8 * i) for i in range(16)]
        self.sections = []
        for i in range(nsections):
            at = opt + opt_size + i * 40
            name = data[at:at + 8].rstrip(b"\0").decode("ascii", "replace")
            vsize, rva, rawsize, rawptr = struct.unpack_from("<IIII", data, at + 8)
            chars = struct.unpack_from("<I", data, at + 36)[0]
            self.sections.append(Section(name, rva, vsize, rawptr, rawsize, chars, at))

    @property
    def key(self):
        """What a build is looked up by: the link's timestamp and the image size."""
        return "%08x-%x" % (self.timestamp, self.size_of_image)

    def section(self, name):
        return next((s for s in self.sections if s.name == name), None)

    def file_offset(self, va):
        # a section's file bytes, its padding past the virtual size included
        rva = va - self.image_base
        for s in self.sections:
            if 0 <= rva - s.rva < s.rawsize:
                return s.rawptr + rva - s.rva
        raise PeError("address %#x is in no section's file bytes" % va)

    def address(self, offset):
        for s in self.sections:
            if s.rawptr <= offset < s.rawptr + s.rawsize:
                return self.image_base + s.rva + offset - s.rawptr
        raise PeError("file offset %#x is in no section" % offset)

    def import_slots(self):
        """The addresses of the import address table's slots."""
        rva, size = self.data_directories[12]          # IMAGE_DIRECTORY_ENTRY_IAT
        return [self.image_base + rva + i for i in range(0, size, 8)]


def map_path(exe):
    return os.path.splitext(exe)[0] + ".map"


def read_map(path):
    """(timestamp, preferred load address, {decorated name: address}) from a
    linker map: its public and static symbols."""
    names = {}
    timestamp = base = None
    with open(path, encoding="latin-1") as handle:
        for line in handle:
            if timestamp is None:
                m = re.match(r"\s*Timestamp is ([0-9a-f]{8})", line)
                if m:
                    timestamp = int(m.group(1), 16)
                    continue
            if base is None:
                m = re.match(r"\s*Preferred load address is ([0-9a-f]+)", line)
                if m:
                    base = int(m.group(1), 16)
                    continue
            m = re.match(r"\s*[0-9a-f]{4}:[0-9a-f]{8}\s+(\S+)\s+([0-9a-f]{16})\s", line)
            if m:
                names.setdefault(m.group(1), int(m.group(2), 16))
    if timestamp is None or base is None:
        raise PeError("%s is not a linker map" % os.path.basename(path))
    return timestamp, base, names
