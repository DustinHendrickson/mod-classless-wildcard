"""Write a changed Android APK and sign it again, with no Android SDK.

The Android client is one APK, and the Hero changes go into
lib/arm64-v8a/libwow.so inside it. Android will not install an APK whose
contents no longer match its signature, and a player has neither the key the
APK was signed with nor the SDK's apksigner and zipalign, so this writes the
APK itself: every entry copied as it was except the ones being replaced, the
old JAR signature files left out, stored entries aligned as zipalign aligns
them, then the whole signed with APK Signature Scheme v2 using a key of the
installer's own.

The key is made once and kept in one PEM file, and the installer passes the
same file every time. Android updates an installed app in place only when the
new APK is signed by the same key as the installed one, so the first patched
APK goes on only after the stock app is uninstalled, and a player who loses
the key file must uninstall again before the next patched APK will install.

The APK declares minSdkVersion 30 and every Android from 7 on reads a v2
signature, so v1 (JAR) and v3 signatures are not written. The v2 format is
https://source.android.com/docs/security/features/apksigning/v2.

Standard library, and the 'cryptography' package for RSA and X.509. That one
is imported only when a key is made or used, so the rest of the installer runs
without it.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import struct
import tempfile
import zlib

KEY_NAME = "Classless Wildcard"         # the certificate's common name
KEY_BITS = 2048
KEY_YEARS = 30

# A stored .so is mapped straight out of the APK, so its data must start on a
# page boundary; 16 KB suits the devices with 16 KB pages and every 4 KB one.
SO_ALIGNMENT = 16384
STORED_ALIGNMENT = 4
# the extra field apksigner pads with: id, size, then the alignment and zeros
ALIGN_EXTRA_ID = 0xD935

CHUNK = 1 << 20                         # v2 digests each section 1 MiB at a time
SIG_BLOCK_MAGIC = b"APK Sig Block 42"
V2_BLOCK_ID = 0x7109871A
RSA_PKCS1_SHA256 = 0x0103

LOCAL_SIG = 0x04034B50
CENTRAL_SIG = 0x02014B50
EOCD_SIG = 0x06054B50
LOCAL = struct.Struct("<IHHHHHIIIHH")           # 30 bytes, then name and extra
CENTRAL = struct.Struct("<IHHHHHHIIIHHHHHII")   # 46 bytes, then name, extra, comment
EOCD = struct.Struct("<IHHHHIIH")               # 22 bytes, then the comment
FLAG_ENCRYPTED = 0x0001
FLAG_DATA_DESCRIPTOR = 0x0008
FLAG_UTF8 = 0x0800

# the JAR signature, which a changed APK would fail; a v1 verifier is never run
V1_MANIFEST = "META-INF/MANIFEST.MF"
V1_SIGNATURE = re.compile(r"META-INF/[^/]+\.(SF|RSA|DSA|EC)", re.IGNORECASE)


class ApkError(Exception):
    """The APK could not be read, written or signed; the message says why."""


# ------------------------------------------------------------------ the key

def _need_cryptography():
    try:
        import cryptography  # noqa: F401
    except ImportError:
        raise ApkError("'cryptography' is missing (python -m pip install --user cryptography)") from None


def load_or_create_key(path):
    """(private key, certificate DER) from the PEM file at path, made there
    first when it does not exist: an RSA key and a self-signed certificate
    for it, both in the one file."""
    _need_cryptography()
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    if os.path.exists(path):
        return _load_key(path)
    key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, KEY_NAME)])
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    cert = (x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=KEY_YEARS * 365 + KEY_YEARS // 4))
            .sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM)
    _write_whole(path, pem)
    return key, cert.public_bytes(serialization.Encoding.DER)


def _load_key(path):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    try:
        with open(path, "rb") as handle:
            text = handle.read()
    except OSError as error:
        raise ApkError("the signing key %s could not be read: %s" % (path, error))
    key = cert = None
    try:
        # each block on its own, so the order in the file does not matter
        for block in re.finditer(rb"-----BEGIN ([A-Z0-9 ]+)-----.*?-----END \1-----", text, re.S):
            label = block.group(1)
            if label.endswith(b"PRIVATE KEY") and key is None:
                key = serialization.load_pem_private_key(block.group(0), password=None)
            elif label == b"CERTIFICATE" and cert is None:
                cert = x509.load_pem_x509_certificate(block.group(0))
    except (ValueError, TypeError) as error:
        raise ApkError("the signing key %s could not be read: %s" % (path, error))
    if key is None or cert is None:
        raise ApkError("%s does not hold both a private key and a certificate" % path)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ApkError("the key in %s is not an RSA key, the only kind this signs with" % path)
    spki = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if key.public_key().public_bytes(*spki) != cert.public_key().public_bytes(*spki):
        raise ApkError("the key and the certificate in %s do not belong together" % path)
    return key, cert.public_bytes(serialization.Encoding.DER)


def _write_whole(path, data):
    """Write a file under a temporary name beside it and rename it into
    place, so a failed write never leaves half a file at path."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, path)
    except BaseException:
        _remove(temp)
        raise


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ------------------------------------------------------------ the zip file

class _Entry:
    """One central directory record."""

    def __init__(self, record, name_raw, extra, comment):
        (_sig, self.made_by, self.needed, self.flags, self.method, self.time, self.date,
         self.crc, self.csize, self.usize, _n, _x, _c, _disk, self.internal, self.external,
         self.offset) = record
        self.name_raw = name_raw
        self.extra = extra
        self.comment = comment
        self.name = name_raw.decode("utf-8" if self.flags & FLAG_UTF8 else "cp437")


def _read_central_directory(handle, size):
    """([entries in central directory order], archive comment)."""
    tail_size = min(size, EOCD.size + 0xFFFF)
    handle.seek(size - tail_size)
    tail = handle.read(tail_size)
    # the last record whose comment runs exactly to the end of the file
    at = tail.rfind(struct.pack("<I", EOCD_SIG))
    while at >= 0 and not (at + EOCD.size <= len(tail)
                           and at + EOCD.size + struct.unpack_from("<H", tail, at + 20)[0] == len(tail)):
        at = tail.rfind(struct.pack("<I", EOCD_SIG), 0, at)
    if at < 0:
        raise ApkError("this is not an APK (no zip end of central directory record)")
    _sig, disk, cd_disk, count_here, count, cd_size, cd_offset, _clen = EOCD.unpack_from(tail, at)
    comment = tail[at + EOCD.size:]
    if count == 0xFFFF or 0xFFFFFFFF in (cd_size, cd_offset):
        raise ApkError("this APK is a zip64 file, which an APK never needs and this does not write")
    if disk or cd_disk or count_here != count:
        raise ApkError("this APK is a zip split across files")
    if cd_offset + cd_size > size - tail_size + at:
        raise ApkError("this APK's central directory runs past its end record")
    handle.seek(cd_offset)
    cd = handle.read(cd_size)
    entries = []
    pos = 0
    for _ in range(count):
        if len(cd) < pos + CENTRAL.size or struct.unpack_from("<I", cd, pos)[0] != CENTRAL_SIG:
            raise ApkError("this APK's central directory is damaged")
        record = CENTRAL.unpack_from(cd, pos)
        name_len, extra_len, comment_len = record[10:13]
        at = pos + CENTRAL.size
        entries.append(_Entry(record, cd[at:at + name_len], cd[at + name_len:at + name_len + extra_len],
                              cd[at + name_len + extra_len:at + name_len + extra_len + comment_len]))
        pos = at + name_len + extra_len + comment_len
    return entries, comment


def _is_v1_signature(name):
    # a JAR reader matches META-INF names in any case
    return name.upper() == V1_MANIFEST or V1_SIGNATURE.fullmatch(name) is not None


def _without_padding(extra):
    """A local extra field with any alignment padding taken out: apksigner's
    0xD935 record, and the zeros zipalign appends. Both tools add theirs after
    the real records, so everything from the first zero id on is padding."""
    kept = b""
    at = 0
    while at + 4 <= len(extra):
        field, size = struct.unpack_from("<HH", extra, at)
        if field == 0 or at + 4 + size > len(extra):
            break
        if field != ALIGN_EXTRA_ID:
            kept += extra[at:at + 4 + size]
        at += 4 + size
    return kept


def _aligned(extra, data_at, alignment):
    """The extra field, lengthened when needed so the entry's data, which
    follows it at data_at + len(extra), starts on a multiple of alignment.
    The padding is one 0xD935 record, which keeps the field well formed."""
    if (data_at + len(extra)) % alignment == 0:
        return extra
    pad = -(data_at + len(extra) + 6) % alignment
    return extra + struct.pack("<HHH", ALIGN_EXTRA_ID, 2 + pad, alignment) + bytes(pad)


# --------------------------------------------------------------- the digest

class _Chunks:
    """The SHA-256 of each 1 MiB chunk of one section, fed in pieces of any
    size: SHA-256 of 0xA5, the chunk's length (uint32) and the chunk."""

    def __init__(self):
        self.digests = []
        self.pending = bytearray()

    def update(self, data):
        view = memoryview(data)
        while view:
            take = min(CHUNK - len(self.pending), len(view))
            self.pending += view[:take]
            view = view[take:]
            if len(self.pending) == CHUNK:
                self._flush()

    def finish(self):
        if self.pending:
            self._flush()
        return self.digests

    def _flush(self):
        self.digests.append(hashlib.sha256(b"\xa5" + struct.pack("<I", len(self.pending))
                                           + self.pending).digest())
        self.pending = bytearray()


def _chunk_digests(data):
    chunks = _Chunks()
    chunks.update(data)
    return chunks.finish()


def _lp(data):
    """A v2 field: its length as uint32, then the bytes."""
    return struct.pack("<I", len(data)) + data


def _signing_block(digest, key, cert_der):
    """The APK Signing Block holding one v2 signer."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    signed_data = (_lp(_lp(struct.pack("<I", RSA_PKCS1_SHA256) + _lp(digest)))   # digests
                   + _lp(_lp(cert_der))                                         # certificates
                   + _lp(b""))                                                  # no additional attributes
    signature = key.sign(signed_data, padding.PKCS1v15(), hashes.SHA256())
    public_key = key.public_key().public_bytes(serialization.Encoding.DER,
                                               serialization.PublicFormat.SubjectPublicKeyInfo)
    signer = (_lp(signed_data)
              + _lp(_lp(struct.pack("<I", RSA_PKCS1_SHA256) + _lp(signature)))
              + _lp(public_key))
    value = _lp(_lp(signer))                                                    # a sequence of one signer
    pairs = struct.pack("<QI", 4 + len(value), V2_BLOCK_ID) + value
    # the size counts everything after the first size field: pairs, size, magic
    size = struct.pack("<Q", len(pairs) + 8 + len(SIG_BLOCK_MAGIC))
    return size + pairs + size + SIG_BLOCK_MAGIC


# ---------------------------------------------------------------- the build

def rebuild_apk(src_apk, out_apk, replace, key_path):
    """Write out_apk from src_apk with each entry named in replace (entry name
    to new bytes) holding its new bytes, then sign it with the key in key_path
    (made there when it does not exist). Every other entry keeps its bytes,
    compression and place in the order; the old JAR signature files are left
    out, along with any old APK Signing Block. out_apk may be src_apk. The
    APK is written beside out_apk under a temporary name and renamed into
    place only when whole. Raises ApkError, or OSError, with out_apk as it was."""
    key, cert_der = load_or_create_key(key_path)
    replace = dict(replace or {})
    folder = os.path.dirname(os.path.abspath(out_apk))
    fd, temp = tempfile.mkstemp(prefix=os.path.basename(out_apk) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as out, open(src_apk, "rb") as src:
            _write_signed(src, out, replace, key, cert_der)
        os.replace(temp, out_apk)
    except BaseException:
        _remove(temp)
        raise


def _write_signed(src, out, replace, key, cert_der):
    src.seek(0, os.SEEK_END)
    entries, comment = _read_central_directory(src, src.tell())
    missing = sorted(set(replace) - {entry.name for entry in entries})
    if missing:
        raise ApkError("the APK has no %s to replace" % ", ".join(missing))

    # Section 1 of the v2 digest is every local entry, from the first byte of
    # the file to the signing block, so it is digested as it is written. The
    # old signing block sat after the last entry and is not copied.
    section1 = _Chunks()

    def emit(data):
        out.write(data)
        section1.update(data)

    central = bytearray()
    count = 0
    pos = 0
    for entry in entries:
        if _is_v1_signature(entry.name):
            continue
        src.seek(entry.offset)
        local = src.read(LOCAL.size)
        if len(local) < LOCAL.size or struct.unpack_from("<I", local)[0] != LOCAL_SIG:
            raise ApkError("%s has no local header where the central directory says" % entry.name)
        if entry.flags & FLAG_ENCRYPTED:
            raise ApkError("%s is encrypted" % entry.name)
        name_len, extra_len = struct.unpack_from("<HH", local, 26)
        extra = src.read(name_len + extra_len)[name_len:]
        data_at = entry.offset + LOCAL.size + name_len + extra_len

        method, crc, csize, usize = entry.method, entry.crc, entry.csize, entry.usize
        new = replace.get(entry.name)
        if new is not None:
            new = bytes(new)
            crc, usize = zlib.crc32(new), len(new)
            # a .so is stored so Android can map it; anything else keeps deflate
            method = 8 if method == 8 and not entry.name.endswith(".so") else 0
            if method == 8:
                packer = zlib.compressobj(9, zlib.DEFLATED, -15)
                new = packer.compress(new) + packer.flush()
            csize = len(new)

        # sizes go in the local header, so no data descriptor follows the data
        flags = entry.flags & ~FLAG_DATA_DESCRIPTOR
        extra = _without_padding(extra)
        if method == 0:
            alignment = SO_ALIGNMENT if entry.name.endswith(".so") else STORED_ALIGNMENT
            extra = _aligned(extra, pos + LOCAL.size + len(entry.name_raw), alignment)
        offset = pos
        if offset + LOCAL.size + len(entry.name_raw) + len(extra) + csize > 0xFFFFFFFF:
            raise ApkError("the APK would need zip64, which this does not write")
        emit(LOCAL.pack(LOCAL_SIG, entry.needed, flags, method, entry.time, entry.date, crc, csize, usize,
                        len(entry.name_raw), len(extra)) + entry.name_raw + extra)
        if new is not None:
            emit(new)
        else:
            src.seek(data_at)
            left = csize
            while left:
                piece = src.read(min(left, CHUNK))
                if not piece:
                    raise ApkError("%s is cut short" % entry.name)
                emit(piece)
                left -= len(piece)
        pos += LOCAL.size + len(entry.name_raw) + len(extra) + csize
        central += CENTRAL.pack(CENTRAL_SIG, entry.made_by, entry.needed, flags, method, entry.time,
                                entry.date, crc, csize, usize, len(entry.name_raw), len(entry.extra),
                                len(entry.comment), 0, entry.internal, entry.external, offset)
        central += entry.name_raw + entry.extra + entry.comment
        count += 1

    # Sections 3 and 4 are the central directory and the end record, the end
    # record digested with the central directory at the signing block's
    # offset: where it is now, before the block goes in.
    block_at = pos
    end = EOCD.pack(EOCD_SIG, 0, 0, count, count, len(central), block_at, len(comment)) + comment
    chunks = section1.finish() + _chunk_digests(central) + _chunk_digests(end)
    digest = hashlib.sha256(b"\x5a" + struct.pack("<I", len(chunks)) + b"".join(chunks)).digest()
    block = _signing_block(digest, key, cert_der)
    if block_at + len(block) + len(central) > 0xFFFFFFFF or count > 0xFFFE:
        raise ApkError("the APK would need zip64, which this does not write")
    out.write(block)
    out.write(central)
    out.write(EOCD.pack(EOCD_SIG, 0, 0, count, count, len(central), block_at + len(block), len(comment))
              + comment)
