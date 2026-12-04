#!/usr/bin/env python3
"""Snapshot an MC55 for review: device info, running programs, the file list of
the system folders, and a registry export (HKLM and HKCU).

  python devdump.py <ip> <pin> [output folder]

Writes into "DeviceDump" next to this script (or the folder you give).
Values whose names look like passwords, PINs, tokens or keys are replaced with
<redacted>. The output is still private: it describes your device and network
setup, so don't publish it or commit it to git.

Needs File Server 1.1 or newer on the device.
"""
import os
import re
import sys
import time

from mc55 import Device

SKIP_DIRS = {"\\Storage Card\\My Music", "\\Storage Card\\Music"}   # nothing useful, can be huge
LIST_ROOTS = ["\\Windows", "\\Program Files", "\\Application", "\\Platform", "\\Storage Card",
              "\\My Documents", "\\Temp", "\\"]
SECRET_WORDS = ("pass", "pwd", "secret", "token", "psk", "wepkey", "credential", "cookie")
PIN = re.compile(r"pin(?![a-z])")   # PIN, UserPin - but not IpInitializeRouter


def is_secret(name):
    n = name.lower()
    return any(w in n for w in SECRET_WORDS) or bool(PIN.search(n))


def walk(dev, path, out, depth=0, max_depth=6, seen=None):
    if seen is None:
        seen = set()
    if path in seen or path in SKIP_DIRS:
        return
    seen.add(path)
    try:
        entries = dev.ls(path)
    except RuntimeError as e:
        out.write(f"{path}\t<error: {e}>\n")
        return
    for kind, size, name in sorted(entries, key=lambda e: (e[0] != "D", e[2].lower())):
        full = path.rstrip("\\") + "\\" + name
        if kind == "D":
            out.write(f"{full}\\\n")
            if depth < max_depth and not (path == "\\" and full in LIST_ROOTS):
                walk(dev, full, out, depth + 1, max_depth, seen)
        else:
            out.write(f"{full}\t{size}\n")


def reg_dump(dev, key, out, counter):
    try:
        keys, values = dev.reg_list(key)
    except RuntimeError as e:
        out.write(f"[{key}]\n; <error: {e}>\n\n")
        return
    out.write(f"[{key}]\n")
    for kind, name, value in values:
        shown = name or "@"
        if is_secret(name):
            text = "<redacted>"
        elif kind == "binary":
            text = value.hex() if len(value) <= 256 else value[:256].hex() + f"...({len(value)} bytes)"
        elif kind == "multi":
            text = " | ".join(value)
        else:
            text = str(value)
        out.write(f"{shown} = {kind}:{text}\n")
    out.write("\n")
    counter[0] += 1
    if counter[0] % 200 == 0:
        print(f"  {counter[0]} keys...", flush=True)
    for k in keys:
        reg_dump(dev, key + "\\" + k, out, counter)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    host, pin = sys.argv[1], sys.argv[2]
    dest = sys.argv[3] if len(sys.argv) > 3 else os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                               "DeviceDump")
    os.makedirs(dest, exist_ok=True)
    try:
        dev = Device(host, pin)  # asks you to check the device key the first time (File Server 1.2+)
    except (OSError, RuntimeError) as e:
        sys.exit(f"Could not connect: {e}")
    started = time.time()
    try:
        print("Device info...")
        with open(os.path.join(dest, "info.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(dev.info()) + "\n")

        print("Running programs...")
        with open(os.path.join(dest, "processes.txt"), "w", encoding="utf-8") as f:
            for pid, threads, exe in sorted(dev.ps(), key=lambda p: p[2].lower()):
                f.write(f"{pid:#010x}\t{threads}\t{exe}\n")

        print("File lists...")
        with open(os.path.join(dest, "files.txt"), "w", encoding="utf-8") as f:
            for root in LIST_ROOTS:
                f.write(f"# {root}\n")
                walk(dev, root, f, max_depth=0 if root == "\\" else 6)
                f.write("\n")

        for hive in ("HKLM", "HKCU", "HKCR"):
            print(f"Registry {hive} (this takes a few minutes)...")
            counter = [0]
            with open(os.path.join(dest, f"registry-{hive}.txt"), "w", encoding="utf-8") as f:
                reg_dump(dev, hive, f, counter)
            print(f"  {counter[0]} keys")
    finally:
        dev.close()
    print(f"Done in {time.time() - started:.0f}s -> {dest}")


if __name__ == "__main__":
    main()
