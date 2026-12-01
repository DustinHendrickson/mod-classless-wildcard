"""The Hero changes to dustins-client's Windows x64 build (Wow64.exe, WowClient64.exe).

Each player builds this client from source, so no two need have the same
program and nothing is shipped: gen_x64_patch.learn() works a build's patch
out on the player's PC, from the program and the .map its link wrote, and
keeps it here, in x64_patch.local.json (git-ignored), keyed by the link's
timestamp and the image size. The rules are armpatch's: a program is patched
only when every part holds its stock bytes, read as patched only when every
part holds its patched bytes, and left alone otherwise. The stock program is
kept beside it as <name>.classless-bak. A Windows program is not signed.

Standard library only.
"""

from __future__ import annotations

import json
import os
import shutil

from . import pe

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_MANIFEST = os.path.join(HERE, "x64_patch.local.json")

UNPATCHED = "unpatched"
PATCHED = "patched"
UNKNOWN = "unknown"


def _load():
    try:
        with open(LOCAL_MANIFEST, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {"builds": []}


def _save(local):
    with open(LOCAL_MANIFEST, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(local, handle, indent=1)
        handle.write("\n")


def save_local_build(entry):
    local = _load()
    local["builds"] = [b for b in local.get("builds", []) if b["key"] != entry["key"]] + [entry]
    _save(local)


def remove_local_build(key):
    local = _load()
    builds = [b for b in local.get("builds", []) if b["key"] != key]
    if builds:
        local["builds"] = builds
        _save(local)
    elif os.path.exists(LOCAL_MANIFEST):
        os.remove(LOCAL_MANIFEST)


def build_key(data):
    try:
        return pe.Pe(data).key
    except pe.PeError:
        return None


def _parts(build):
    for group in build["groups"]:
        for off, stock, patched in group["parts"]:
            yield off, bytes.fromhex(stock), bytes.fromhex(patched)


def identify(data):
    """(build entry, 'apply' or 'done') for these bytes, or (None, None)."""
    key = build_key(data)
    for build in _load().get("builds", []):
        if key and build["key"] == key:
            states = set()
            for off, stock, patched in _parts(build):
                here = bytes(data[off:off + len(stock)])
                states.add("apply" if here == stock else "done" if here == patched else "absent")
            state = states.pop() if len(states) == 1 and "absent" not in states else "absent"
            return (build, state) if state != "absent" else (None, None)
    return None, None


def inspect(path):
    """(state, key, label) for a program file."""
    with open(path, "rb") as handle:
        data = handle.read()
    build, state = identify(data)
    if not build:
        return UNKNOWN, build_key(data), None
    return (PATCHED if state == "done" else UNPATCHED), build["key"], build["label"]


def patched_bytes(data, patched=True):
    """The program's bytes with every group applied (or reverted). Raises
    RuntimeError for a build this PC has not worked out."""
    build, _state = identify(data)
    if not build:
        raise RuntimeError("this program is not a build the Hero patch has worked out (build %s). "
                           "Nothing was written." % (build_key(data) or "unreadable"))
    out = bytearray(data)
    for off, stock, new in _parts(build):
        value = new if patched else stock
        out[off:off + len(value)] = value
    return bytes(out), build


def backup_path(path):
    return path + ".classless-bak"


def patch_file(path):
    """Patch the program in place, keeping the stock file beside it first.
    Returns a summary line; raises RuntimeError with the file left as it was."""
    state, key, label = inspect(path)
    if state == PATCHED:
        return "already has the Hero changes (%s)" % label
    if state == UNKNOWN:
        raise RuntimeError("this is not a build the Hero patch has worked out (build %s), so it was not "
                           "touched" % (key or "unreadable"))
    backup = backup_path(path)
    kept = not os.path.exists(backup)
    if kept:
        shutil.copy2(path, backup)
    with open(path, "rb") as handle:
        data = handle.read()
    new, _build = patched_bytes(data, True)
    with open(path, "wb") as handle:
        handle.write(new)
    return "Hero changes written (%s)%s" % (
        label, "; the stock file is kept as %s" % os.path.basename(backup) if kept else "")


def has_file_changes(path) -> bool:
    return os.path.isfile(backup_path(path)) or inspect(path)[0] == PATCHED


def restore_file(path):
    """Put the stock program back. Returns a summary line."""
    backup = backup_path(path)
    if os.path.isfile(backup):
        shutil.copy2(backup, path)
        os.remove(backup)
        return "restored from %s" % os.path.basename(backup)
    if inspect(path)[0] != PATCHED:
        return "has no Hero changes; left alone"
    with open(path, "rb") as handle:
        data = handle.read()
    new, _build = patched_bytes(data, False)
    with open(path, "wb") as handle:
        handle.write(new)
    return "Hero changes taken out"
