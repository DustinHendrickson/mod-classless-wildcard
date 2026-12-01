#!/usr/bin/env python3
"""Rebuild and sign the Android client's APK with lib/apksign.py, and check it.

    python test_apksign.py [WoW-3.3.5a-Android-arm64.apk] [--keep]

Replaces lib/arm64-v8a/libwow.so with itself plus 4096 zero bytes under a key
made for the run, then checks that every other entry came across unchanged,
the old JAR signature files are gone, stored entries sit where zipalign puts
them, and the v2 signature holds: by a verifier written here from the spec,
and by the Android SDK's apksigner and zipalign when they are installed (a
player's PC has neither, so those checks are skipped there). Signs the output
a second time with the same key, then flips a byte of libwow.so and a byte of
the signature to show both verifiers refuse them. Everything is written to a
temporary folder, removed afterwards unless --keep. Exits non-zero on any
failure.

Needs `pip install cryptography`.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from lib import apksign  # noqa: E402

DEFAULT_APK = (r"C:\Users\dusti\AppData\Local\Temp\claude\489978c17f752379"
               r"\3acb325a-f4f0-4560-86d3-aacd8dbb6615\scratchpad\builds\android\WoW-3.3.5a-Android-arm64.apk")
LIB = "lib/arm64-v8a/libwow.so"
MAGIC = b"APK Sig Block 42"
V2_ID = 0x7109871A
RSA_SHA256 = 0x0103
JAR_SIGNATURE = re.compile(r"META-INF/(MANIFEST\.MF|[^/]+\.(SF|RSA|DSA|EC))", re.IGNORECASE)
TOOLS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "build-tools", "35.0.1")
APKSIGNER = os.path.join(TOOLS, "apksigner.bat")
ZIPALIGN = os.path.join(TOOLS, "zipalign.exe")
V2_LINE = "Verified using v2 scheme (APK Signature Scheme v2): true"
SPKI = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
FAILURES = []


def check(label, condition, detail=""):
    print("  [%s] %s%s" % ("ok  " if condition else "FAIL", label, (" -- " + detail) if detail else ""))
    if not condition:
        FAILURES.append(label)


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def entries(path):
    """{name: (method, raw data, data offset)} in central directory order."""
    data = read(path)
    found = {}
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            name_len, extra_len = struct.unpack_from("<HH", data, info.header_offset + 26)
            at = info.header_offset + 30 + name_len + extra_len
            found[info.filename] = (info.compress_type, data[at:at + info.compress_size], at)
    return found


def alignment_faults(found):
    """[(name, offset)] for stored entries whose data is off its boundary:
    16384 for a .so, 4 for anything else."""
    return [(name, at) for name, (method, _raw, at) in found.items()
            if method == 0 and at % (16384 if name.endswith(".so") else 4)]


# ------------------------------------------- a v2 verifier, from the spec alone

def end_record(data):
    at = data.rfind(b"PK\x05\x06")
    while at >= 0 and at + 22 + struct.unpack_from("<H", data, at + 20)[0] != len(data):
        at = data.rfind(b"PK\x05\x06", 0, at)
    return at


def fields(buf):
    """The uint32-length-prefixed fields of a v2 sequence, all of them."""
    out = []
    at = 0
    while at < len(buf):
        if at + 4 > len(buf):
            raise ValueError("a field length is cut short")
        size = struct.unpack_from("<I", buf, at)[0]
        if at + 4 + size > len(buf):
            raise ValueError("a field runs past the one holding it")
        out.append(buf[at + 4:at + 4 + size])
        at += 4 + size
    return out


def id_and_bytes(buf):
    """A uint32 algorithm id, then one length-prefixed byte string."""
    value = fields(buf[4:])
    if len(value) != 1:
        raise ValueError("an algorithm record holds %d fields" % len(value))
    return struct.unpack_from("<I", buf)[0], value[0]


def signing_block(data):
    """(block offset, central directory offset, end record offset, {pair id:
    (value offset, value)}), or raises ValueError."""
    end = end_record(data)
    if end < 0:
        raise ValueError("no end of central directory record")
    cd_size, cd_at = struct.unpack_from("<II", data, end + 12)
    if cd_at + cd_size != end:
        raise ValueError("the central directory does not run up to the end record")
    if data[cd_at - 16:cd_at] != MAGIC:
        raise ValueError("no APK Signing Block before the central directory")
    size = struct.unpack_from("<Q", data, cd_at - 24)[0]
    block_at = cd_at - 8 - size
    if block_at < 0 or struct.unpack_from("<Q", data, block_at)[0] != size:
        raise ValueError("the block's two size fields disagree")
    pairs = {}
    at = block_at + 8
    while at < cd_at - 24:
        length, pair_id = struct.unpack_from("<QI", data, at)
        pairs[pair_id] = (at + 12, data[at + 12:at + 8 + length])
        at += 8 + length
    if at != cd_at - 24:
        raise ValueError("the block's id-value pairs do not fill it exactly")
    return block_at, cd_at, end, pairs


def content_digest(data, block_at, cd_at, end):
    """The v2 digest: SHA-256 over every 1 MiB chunk of the entries, the
    central directory and the end record (its central directory offset read
    as the signing block's), each chunk hashed as 0xA5, length, bytes."""
    record = bytearray(data[end:])
    struct.pack_into("<I", record, 16, block_at)
    chunks = []
    for section in (memoryview(data)[:block_at], memoryview(data)[cd_at:end], memoryview(bytes(record))):
        for at in range(0, len(section), 1 << 20):
            piece = section[at:at + (1 << 20)]
            one = hashlib.sha256(b"\xa5")
            one.update(struct.pack("<I", len(piece)))
            one.update(piece)
            chunks.append(one.digest())
    top = hashlib.sha256(b"\x5a")
    top.update(struct.pack("<I", len(chunks)))
    for chunk in chunks:
        top.update(chunk)
    return top.digest()


def v2_verify(path):
    """(True, detail, first signer's certificate DER) when the APK's v2
    signature holds, else (False, why, None)."""
    data = read(path)
    try:
        block_at, cd_at, end, pairs = signing_block(data)
        if V2_ID not in pairs:
            return False, "no v2 signature in the signing block (ids %s)" % [hex(i) for i in pairs], None
        outer = fields(pairs[V2_ID][1])
        if len(outer) != 1:
            return False, "the v2 value is not one sequence of signers", None
        signers = fields(outer[0])
        if not signers:
            return False, "the v2 signature has no signers", None
        expected = content_digest(data, block_at, cd_at, end)
        names, first_cert = [], None
        for signer in signers:
            parts = fields(signer)
            if len(parts) < 3:
                return False, "a signer has %d fields, not 3" % len(parts), None
            signed_data, signatures, public_key = parts[:3]
            sigs = [id_and_bytes(s) for s in fields(signatures)]
            rsa_sigs = [sig for alg, sig in sigs if alg == RSA_SHA256]
            if not rsa_sigs:
                return False, "no RSA PKCS#1 SHA-256 signature (algorithms %s)" % [hex(a) for a, _ in sigs], None
            try:
                serialization.load_der_public_key(public_key).verify(
                    rsa_sigs[0], signed_data, padding.PKCS1v15(), hashes.SHA256())
            except InvalidSignature:
                return False, "the RSA signature over the signed data does not verify", None
            inner = fields(signed_data)
            if len(inner) < 3:
                return False, "the signed data has %d fields, not 3" % len(inner), None
            digests = [id_and_bytes(d) for d in fields(inner[0])]
            certs = fields(inner[1])
            if [a for a, _ in digests] != [a for a, _ in sigs]:
                return False, "the digest and signature algorithm lists differ", None
            if not certs:
                return False, "a signer has no certificate", None
            cert = x509.load_der_x509_certificate(certs[0])
            if cert.public_key().public_bytes(*SPKI) != public_key:
                return False, "the certificate is not for the signing key", None
            signed = dict(digests)[RSA_SHA256]
            if signed != expected:
                return False, "the content digest does not match the file (signed %s, file %s)" % (
                    signed.hex()[:16], expected.hex()[:16]), None
            names.append(cert.subject.rfc4514_string())
            first_cert = first_cert or certs[0]
    except (ValueError, struct.error, KeyError) as error:
        return False, "the signing block is malformed: %s" % error, None
    return True, "%d signer: %s" % (len(signers), "; ".join(names)), first_cert


def signature_offset(data):
    """The file offset of the first v2 signer's signature bytes."""
    _block_at, _cd_at, _end, pairs = signing_block(data)
    at = pairs[V2_ID][0]
    at += 4 + 4                                     # the signer sequence, the first signer
    at += 4 + struct.unpack_from("<I", data, at)[0]  # past the signed data
    return at + 4 + 4 + 4 + 4                       # signatures, the record, its id, its length


# -------------------------------------------------------------- the SDK tools

def sdk_present():
    return os.name == "nt" and os.path.isfile(APKSIGNER) and os.path.isfile(ZIPALIGN)


def apksigner(path):
    result = subprocess.run(["cmd", "/c", APKSIGNER, "verify", "--verbose", "--min-sdk-version", "30", path],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return result.returncode, result.stdout


def zipalign(path):
    result = subprocess.run([ZIPALIGN, "-c", "-P", "16", "4", path],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return result.returncode, result.stdout


def first_error(text):
    lines = [line for line in text.splitlines() if line.startswith(("ERROR", "DOES NOT VERIFY"))]
    return " | ".join(lines[:2]) or (text.strip().splitlines() or ["no output"])[-1]


def sdk_accepts(path, what):
    code, text = apksigner(path)
    check("apksigner verify --min-sdk-version 30 says v2 verified (%s)" % what,
          code == 0 and V2_LINE in text, "" if code == 0 and V2_LINE in text else first_error(text))
    code, text = zipalign(path)
    check("zipalign -c -P 16 4 passes (%s)" % what, code == 0, text.strip()[-200:])


# ------------------------------------------------------------------ the run

def run(apk, work):
    key_path = os.path.join(work, "test-key.pem")
    out1 = os.path.join(work, "patched.apk")
    sdk = sdk_present()

    print("== the stock APK")
    stock = entries(apk)
    with zipfile.ZipFile(apk) as archive:
        old_lib = archive.read(LIB)
    new_lib = old_lib + bytes(4096)
    dropped = [name for name in stock if JAR_SIGNATURE.fullmatch(name)]
    print("  %d entries, libwow.so %d bytes (method %d), JAR signature files %s"
          % (len(stock), len(old_lib), stock[LIB][0], dropped))
    ok, detail, stock_cert = v2_verify(apk)
    check("the verifier written here accepts the stock APK's own v2 signature (the SDK's signer)", ok, detail)

    print("== the key")
    check("there is no key file before the first build", not os.path.exists(key_path))
    apksign.rebuild_apk(apk, out1, {LIB: new_lib}, key_path)
    check("the first build makes one", os.path.isfile(key_path))
    pem = read(key_path)
    check("it holds the private key and the certificate as PEM",
          b"-----BEGIN PRIVATE KEY-----" in pem and b"-----BEGIN CERTIFICATE-----" in pem)
    key, cert_der = apksign.load_or_create_key(key_path)
    check("loading it again leaves the file as it was", read(key_path) == pem)
    cert = x509.load_der_x509_certificate(cert_der)
    cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    years = (cert.not_valid_after_utc - cert.not_valid_before_utc).days / 365.25
    check("RSA 2048, self-signed with SHA-256, CN %r, valid %.2f years" % (cn, years),
          isinstance(key, rsa.RSAPrivateKey) and key.key_size == 2048 and cert.issuer == cert.subject
          and isinstance(cert.signature_hash_algorithm, hashes.SHA256) and cn == "Classless Wildcard"
          and 29.95 < years < 30.05)
    check("the key and the certificate belong together",
          key.public_key().public_bytes(*SPKI) == cert.public_key().public_bytes(*SPKI))

    print("== the entries")
    out = entries(out1)
    expected = [name for name in stock if name not in dropped]
    check("the entries keep their order, less the %d JAR signature files" % len(dropped),
          list(out) == expected, "" if list(out) == expected else "%s" % list(out))
    check("none of the JAR signature files is left",
          dropped and not [name for name in out if JAR_SIGNATURE.fullmatch(name)], "%s" % dropped)
    others = [name for name in expected if name != LIB]
    changed = [name for name in others if out[name][:2] != stock[name][:2]]
    check("the other %d entries keep their bytes and compression method" % len(others),
          others and not changed, "%s" % changed[:4] if changed else "")
    with zipfile.ZipFile(out1) as archive:
        got_lib = archive.read(LIB)
        bad_crc = archive.testzip()
    check("libwow.so holds the new bytes (%d) and is stored" % len(new_lib),
          got_lib == new_lib and out[LIB][0] == 0)
    check("zipfile reads every entry back with a good CRC", bad_crc is None, bad_crc or "")

    print("== alignment")
    lib_at = out[LIB][2]
    check("libwow.so's data starts on a 16384-byte boundary", lib_at % 16384 == 0, "offset %d" % lib_at)
    stored = [name for name, (method, _raw, _at) in out.items() if method == 0 and name != LIB]
    faults = alignment_faults(out)
    check("the other %d stored entries start on 4-byte boundaries" % len(stored),
          stored and not faults, "%s" % faults[:4] if faults else "")
    plain = os.path.join(work, "unaligned.zip")
    with zipfile.ZipFile(plain, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("a.txt", b"abc")
        archive.writestr("lib/arm64-v8a/x.so", b"\x7fELF" + bytes(60))
    check("falsified: the alignment check flags a zip zipfile wrote with no alignment",
          len(alignment_faults(entries(plain))) == 2, "%s" % alignment_faults(entries(plain)))

    print("== the v2 signature, by the verifier written here")
    ok, detail, signed_cert = v2_verify(out1)
    check("the v2 signature verifies", ok, detail)
    check("it is signed with the test key's certificate", signed_cert == cert_der)
    check("not with the stock APK's", stock_cert is not None and signed_cert != stock_cert)
    data1 = read(out1)
    block_at, _cd_at, _end, pairs = signing_block(data1)
    last_end = max(at + len(raw) for _method, raw, at in out.values())
    check("the signing block starts where the last entry's data ends",
          block_at == last_end, "block %d, data end %d" % (block_at, last_end))
    check("the block holds the v2 signature alone", list(pairs) == [V2_ID], "%s" % [hex(i) for i in pairs])

    print("== apksigner and zipalign")
    if sdk:
        sdk_accepts(out1, "the rebuilt APK")
        code, _text = zipalign(plain)
        check("falsified: zipalign -c -P 16 4 refuses the zip with no alignment", code != 0)
    else:
        print("  [skip] no Android SDK at %s, so apksigner and zipalign are not run" % TOOLS)

    print("== signing the output again")
    out2 = os.path.join(work, "patched-again.apk")
    apksign.rebuild_apk(out1, out2, {LIB: new_lib}, key_path)
    check("the same key file is used, unchanged", read(key_path) == pem)
    ok, detail, cert2 = v2_verify(out2)
    check("the v2 signature verifies", ok, detail)
    check("with the same certificate", cert2 == cert_der)
    data2 = read(out2)
    check("one signing block: the first one was not carried over",
          data2.count(MAGIC) == 1 + new_lib.count(MAGIC), "%d copies of the magic" % data2.count(MAGIC))
    check("the same bytes as the first build (the layout and signature are stable)", data2 == data1)
    if sdk:
        sdk_accepts(out2, "signed twice")
    apksign.rebuild_apk(out2, out2, {}, key_path)
    ok, detail, _cert = v2_verify(out2)
    check("rebuilt onto itself, it still verifies", ok and read(out2) == data1, detail)

    print("== falsification")
    tampered = os.path.join(work, "tampered-lib.apk")
    raw = bytearray(data1)
    raw[lib_at + len(new_lib) // 2] ^= 0x01
    with open(tampered, "wb") as handle:
        handle.write(raw)
    ok, detail, _cert = v2_verify(tampered)
    check("a byte of libwow.so flipped: the verifier written here refuses it",
          not ok and "content digest" in detail, detail)
    if sdk:
        code, text = apksigner(tampered)
        check("and so does apksigner", code != 0 and V2_LINE not in text, first_error(text))
    bad_sig = os.path.join(work, "tampered-signature.apk")
    raw = bytearray(data1)
    raw[signature_offset(data1) + 100] ^= 0x01
    with open(bad_sig, "wb") as handle:
        handle.write(raw)
    ok, detail, _cert = v2_verify(bad_sig)
    check("a byte of the signature flipped: the verifier written here refuses it",
          not ok and "RSA signature" in detail, detail)
    if sdk:
        code, text = apksigner(bad_sig)
        check("and so does apksigner", code != 0 and V2_LINE not in text, first_error(text))

    print()
    if FAILURES:
        print("%d check(s) failed" % len(FAILURES))
        return 1
    print("all apksign checks pass")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("apk", nargs="?", default=DEFAULT_APK)
    ap.add_argument("--keep", action="store_true", help="keep the temporary folder and what is in it")
    args = ap.parse_args(argv)
    work = tempfile.mkdtemp(prefix="classless-apksign-")
    try:
        return run(args.apk, work)
    finally:
        if args.keep:
            print("outputs kept in %s" % work)
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
