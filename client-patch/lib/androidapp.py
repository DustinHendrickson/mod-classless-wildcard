"""The Android client's APK: find it, patch its game library, sign it again.

The Android client is wowdecomp's Android build, an APK every player of a realm
gets the same copy of, installed on the phone with its game data in
/sdcard/WoW335. lib/armpatch.py knows the bytes to change in its game library
(lib/android.py grows the library first, for the caves); this does the rest on
the player's PC. The player keeps the APK in their PC's game folder beside
Data, the way the Mac app and WoW.nro sit there. The patched copy is written
beside it as <name>-classless.apk and the APK itself is left alone, so it is
always there to go back to.

An APK must be signed, and changing the library breaks the signature, so the
copy is signed again with a key this PC makes once and keeps
(android-signing-key.pem beside the installer, never shipped): later installs
sign with the same key, so a newer patched APK installs over the last one.
Android refuses to install an app over one signed by someone else, so the
first time, the player removes the app the realm handed out before installing
the patched one; WoW335 is shared storage and stays. lib/apksign.py does the
signing (it needs the cryptography library).
"""

from __future__ import annotations

import os
import zipfile

from . import android, armpatch

SUFFIX = "-classless.apk"
INSTALLER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY_FILE = os.path.join(INSTALLER_DIR, "android-signing-key.pem")
# where the game keeps its files on the phone
DEVICE_FOLDER = "/sdcard/WoW335"


class ApkError(Exception):
    """The APK could not be patched or written; the message says why."""


def patched_path(apk):
    stem = apk[:-4] if apk.lower().endswith(".apk") else apk
    return stem + SUFFIX


def find_apk(wow_dir):
    """The Android client's APK beside Data (not a patched copy this wrote),
    or None."""
    try:
        entries = sorted(os.listdir(wow_dir))
    except OSError:
        return None
    for entry in entries:
        path = os.path.join(wow_dir, entry)
        if (entry.lower().endswith(".apk") and not entry.lower().endswith(SUFFIX)
                and os.path.isfile(path) and android.is_game_apk(path)):
            return path
    return None


def inspect(apk):
    """(state, key, label) for the APK's game library (armpatch's states)."""
    try:
        return armpatch.inspect(apk)
    except android.AndroidError:
        return armpatch.UNKNOWN, None, None


def patch(apk, key_file=KEY_FILE):
    """Write the patched, signed copy beside the APK. Returns a summary line;
    raises ApkError with nothing written."""
    from . import apksign
    out = patched_path(apk)
    try:
        library = android.read_library(apk)
        patched, build = armpatch.patched_bytes(library, patched=True)
    except (android.AndroidError, RuntimeError) as error:
        raise ApkError(str(error))
    made_key = not os.path.exists(key_file)
    try:
        apksign.rebuild_apk(apk, out, {android.LIB_PATH: patched}, key_file)
    except (OSError, zipfile.BadZipFile, ValueError, apksign.ApkError) as error:
        raise ApkError("the patched APK could not be written (%s)" % error)
    # the copy must read back as patched
    if armpatch.inspect(out)[0] != armpatch.PATCHED:
        os.remove(out)
        raise ApkError("the patched APK did not read back as patched")
    return "Hero changes written to %s (%s)%s" % (
        os.path.basename(out), build["label"],
        "; signed with a new key kept as %s" % os.path.basename(key_file) if made_key else "")


def remove_patched(apk):
    """Delete the patched copy, if there is one. Returns a summary line."""
    out = patched_path(apk)
    if os.path.isfile(out):
        os.remove(out)
        return "removed %s (put the realm's own APK back on the phone)" % os.path.basename(out)
    return "no patched copy; left alone"
