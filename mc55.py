#!/usr/bin/env python3
"""PC client for MC55FileServer (Wi-Fi file transfer to a Windows Mobile device).

Usage examples (forward slashes are converted to device backslashes):
  python mc55.py 192.168.1.50 1234 ls
  python mc55.py 192.168.1.50 1234 ls "/Storage Card"
  python mc55.py 192.168.1.50 1234 get "/My Documents/data.csv"
  python mc55.py 192.168.1.50 1234 put report.txt "/Storage Card/"
  python mc55.py 192.168.1.50 1234 rm "/Storage Card/old.txt"
  python mc55.py 192.168.1.50 1234 mkdir "/Storage Card/backup"

Remote admin (File Server 1.1+):
  python mc55.py 192.168.1.50 1234 info
  python mc55.py 192.168.1.50 1234 ps
  python mc55.py 192.168.1.50 1234 kill 0x2a3f0012
  python mc55.py 192.168.1.50 1234 run "/Windows/pword.exe"
  python mc55.py 192.168.1.50 1234 shot screen.bmp
  python mc55.py 192.168.1.50 1234 tap 120 200
  python mc55.py 192.168.1.50 1234 key enter        (or a number, or several keys)
  python mc55.py 192.168.1.50 1234 text "hello"
  python mc55.py 192.168.1.50 1234 reg "HKLM/Software/CeTls"
  python mc55.py 192.168.1.50 1234 regset "HKLM/Software/CeTls" NoTls13 dword 1
  python mc55.py 192.168.1.50 1234 regdel "HKLM/Software/CeTls" NoTls13
  python mc55.py 192.168.1.50 1234 led 1 2          (LED 1: 0 off, 1 on, 2 blink)

Encryption (File Server 1.2+): the connection is TLS 1.3, and the device proves
who it is with its own key. The first time you connect to a device you're shown
its key fingerprint: compare it with the "Key:" line on the device screen. After
that it's remembered (in ~/.mc55_known_devices.json) and a device whose key
doesn't match is refused, so nobody on the network can pretend to be it and
collect your PIN. If you reinstalled File Server (new key), forget the old one:
  python mc55.py --forget 192.168.1.50
"""
import argparse
import hashlib
import json
import os
import socket
import ssl
import struct
import sys

PORT = 5050
CHUNK = 32768


def dev_path(p):
    """Convert a user-supplied path to a Windows Mobile path."""
    p = p.replace("/", "\\")
    if not p.startswith("\\"):
        p = "\\" + p
    return p


# Virtual-key codes for the "key" command (anything else: give the number).
KEYS = {
    "enter": 0x0D, "back": 0x08, "backspace": 0x08, "tab": 0x09, "esc": 0x1B,
    "space": 0x20, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "softleft": 0x70, "softright": 0x71, "f1": 0x70, "f2": 0x71,
    "home": 0x5B, "start": 0x5B, "talk": 0x72, "end": 0x73, "delete": 0x2E,
}


def key_code(name):
    n = name.lower()
    if n in KEYS:
        return KEYS[n]
    return int(n, 0)


def reg_key(p):
    """HKLM/Software/x -> HKLM\\Software\\x"""
    return p.replace("/", "\\").strip("\\")


def esc(t):
    return t.replace("%", "%25").replace("\t", "%09").replace("\r", "%0D").replace("\n", "%0A")


def unesc(t):
    return (t.replace("%0A", "\n").replace("%0a", "\n").replace("%0D", "\r").replace("%0d", "\r")
             .replace("%09", "\t").replace("%25", "%"))


def rle565_decode(data, width, height):
    """Expand SHOT's rle565 data to raw little-endian RGB565 pixels."""
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        hdr = data[i] | data[i + 1] << 8
        i += 2
        if hdr & 0x8000:
            out += data[i:i + 2] * (hdr & 0x7FFF)
            i += 2
        else:
            out += data[i:i + 2 * hdr]
            i += 2 * hdr
    need = width * height * 2
    if len(out) != need:
        raise RuntimeError(f"bad screenshot data ({len(out)} of {need} bytes)")
    return bytes(out)


def bmp565(pixels, width, height):
    """A top-down 16-bit BMP file for raw RGB565 pixels."""
    stride = (width * 2 + 3) & ~3
    rows = pixels if stride == width * 2 else b"".join(
        pixels[y * width * 2:(y + 1) * width * 2].ljust(stride, b"\0") for y in range(height))
    header_size = 14 + 40 + 12
    file_header = struct.pack("<2sIHHI", b"BM", header_size + len(rows), 0, 0, header_size)
    info = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 16, 3, len(rows), 2835, 2835, 0, 0)
    masks = struct.pack("<III", 0xF800, 0x07E0, 0x001F)
    return file_header + info + masks + rows


def progress(done, total, label):
    if total:
        pct = done * 100 // total
        sys.stdout.write(f"\r{label}: {done:,}/{total:,} bytes ({pct}%)")
    else:
        sys.stdout.write(f"\r{label}: {done:,} bytes")
    sys.stdout.flush()


KNOWN_DEVICES = os.path.join(os.path.expanduser("~"), ".mc55_known_devices.json")


class KeyRejected(RuntimeError):
    """The device's key wasn't confirmed, or doesn't match the one remembered."""


def short_fingerprint(fp):
    """First 16 hex digits in groups of four, as File Server shows them: 4F2A-91C7-0B3E-55D1."""
    return "-".join(fp[i:i + 4] for i in range(0, 16, 4))


def _load_known():
    try:
        with open(KNOWN_DEVICES, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("keys", {})
            data.setdefault("hosts", {})
            return data
    except (OSError, ValueError):
        pass
    return {"keys": {}, "hosts": {}}


def _save_known(data):
    tmp = KNOWN_DEVICES + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, KNOWN_DEVICES)


def forget_device(host):
    """Forget the key remembered for host. Returns True if there was one."""
    data = _load_known()
    fp = data["hosts"].pop(host, None)
    if fp is None:
        return False
    data["keys"].pop(fp, None)
    for h in [h for h, f in data["hosts"].items() if f == fp]:
        del data["hosts"][h]
    _save_known(data)
    return True


def check_key(host, fp, confirm):
    """Trust on first use. A key seen before is accepted on any address (DHCP moves
    devices around). A new key needs confirm(host, short, full, old_short) to say
    yes; old_short is set when this address belonged to a different key before."""
    data = _load_known()
    if fp in data["keys"]:
        if data["hosts"].get(host) != fp:
            data["hosts"][host] = fp
            _save_known(data)
        return
    old = data["hosts"].get(host)
    old_short = short_fingerprint(old) if old else None
    if confirm is None or not confirm(host, short_fingerprint(fp), fp, old_short):
        if old_short:
            raise KeyRejected(
                f"{host} has a different key ({short_fingerprint(fp)}) from the one remembered ({old_short}). "
                "If you reinstalled File Server, forget the old key and connect again; "
                "otherwise something on the network may be pretending to be the device.")
        raise KeyRejected(f"the device key {short_fingerprint(fp)} wasn't confirmed")
    if old:
        data["keys"].pop(old, None)
    data["keys"][fp] = {"host": host}
    data["hosts"][host] = fp
    _save_known(data)


def cli_confirm(host, short, full, old_short):
    """Asks on the terminal (refuses if there's no terminal to ask on)."""
    if not sys.stdin.isatty():
        return False
    print()
    if old_short:
        print(f"WARNING: {host} used to have the key {old_short}, but now shows {short}.")
        print("That's expected only if File Server was reinstalled. Otherwise, don't connect.")
    else:
        print(f"First connection to {host}.")
    print(f"  Device key: {short}")
    print(f"  (full SHA-256: {full})")
    answer = input("Does this match the Key: line on the device screen? [y/N] ")
    return answer.strip().lower() in ("y", "yes")


class Device:
    def __init__(self, host, pin, port=PORT, confirm=cli_confirm):
        """confirm(host, short, full, old_short) -> bool is asked about a key the PC
        hasn't seen before; the PIN is only sent once the key is trusted."""
        raw = socket.create_connection((host, port), timeout=30)
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            # The device's certificate is self-signed: it's checked by its fingerprint below.
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            self.sock = ctx.wrap_socket(raw)
        except ssl.SSLError as e:
            raw.close()
            raise ConnectionError(f"encrypted connection failed ({e.reason or e}). "
                                  "The device needs File Server 1.2 or later.") from None
        except BaseException:
            raw.close()
            raise
        self.rfile = self.sock.makefile("rb")
        try:
            self.fingerprint = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest().upper()
            check_key(host, self.fingerprint, confirm)
            self.command(f"AUTH {pin}")
        except BaseException:
            self.abort()  # wrong PIN or no answer: don't leak the socket
            raise

    def close(self):
        try:
            self._send_line("QUIT")
        except OSError:
            pass
        self.abort()

    def abort(self):
        """Drop the connection immediately so the device can accept a new one."""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.rfile.close()
        except OSError:
            pass
        self.sock.close()

    def ping(self):
        self.command("PING")

    # --- low level ---
    def _send_line(self, line):
        self.sock.sendall((line + "\n").encode("utf-8"))

    def _read_line(self):
        line = self.rfile.readline()
        if not line:
            raise ConnectionError("device closed the connection")
        return line.decode("utf-8").rstrip("\r\n")

    def _expect_ok(self):
        resp = self._read_line()
        if resp.startswith("ERR"):
            raise RuntimeError(resp[4:] or "device error")
        if not resp.startswith("OK"):
            raise RuntimeError(f"unexpected reply: {resp!r}")
        return resp[3:]

    def command(self, line):
        self._send_line(line)
        return self._expect_ok()

    # --- operations ---
    def ls(self, path):
        count = int(self.command(f"LIST {path}"))
        entries = []
        for _ in range(count):
            kind, size, name = self._read_line().split(" ", 2)
            entries.append((kind, int(size), name))
        return entries

    def get(self, remote, local, on_progress=None):
        """Download a file. on_progress(done, total) is called after each chunk."""
        f = open(local, "wb")  # open first so a local error can't desync the stream
        try:
            try:
                size = int(self.command(f"GET {remote}"))
                done = 0
                while done < size:
                    data = self.rfile.read(min(CHUNK, size - done))
                    if not data:
                        raise ConnectionError("connection lost during download")
                    f.write(data)
                    done += len(data)
                    if on_progress:
                        on_progress(done, size)
            finally:
                f.close()
        except BaseException:
            try:
                os.remove(local)
            except OSError:
                pass
            raise

    def put(self, local, remote, on_progress=None):
        """Upload a file. on_progress(done, total) is called after each chunk."""
        with open(local, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            self._send_line(f"PUT {size} {remote}")
            done = 0
            while done < size:
                data = f.read(min(CHUNK, size - done))
                if not data:
                    raise OSError(f"{local} changed size during upload")
                self.sock.sendall(data)
                done += len(data)
                if on_progress:
                    on_progress(done, size)
        self._expect_ok()

    # --- remote admin (File Server 1.1+) ---
    def _lines(self, line):
        count = int(self.command(line))
        return [self._read_line() for _ in range(count)]

    def info(self):
        return self._lines("INFO")

    def ps(self):
        """[(pid, threads, exe)]"""
        procs = []
        for l in self._lines("PS"):
            pid, threads, exe = l.split("\t", 2)
            procs.append((int(pid), int(threads), exe))
        return procs

    def kill(self, pid):
        self.command(f"KILL {pid}")

    def run(self, path, args=""):
        """Start a program (or open a document); returns its process id (0 if unknown)."""
        return int(self.command(f"RUN {path}\t{args}" if args else f"RUN {path}") or 0)

    def reg_list(self, key):
        """([subkeys], [(type, name, value)]) - multi values are lists, binary is bytes."""
        keys, values = [], []
        for l in self._lines(f"REGLIST {key}"):
            f = l.split("\t")
            if f[0] == "K":
                keys.append(unesc(f[1]))
            else:
                kind, name, text = f[1], unesc(f[2]), unesc(f[3])
                if kind in ("dword", "qword"):
                    value = int(text)
                elif kind == "multi":
                    value = text.split("\n") if text else []
                elif kind == "binary":
                    value = bytes.fromhex(text)
                else:
                    value = text
                values.append((kind, name, value))
        return keys, values

    def reg_set(self, key, name, kind, value):
        if kind == "multi" and not isinstance(value, str):
            value = "\n".join(value)
        elif kind == "binary" and isinstance(value, (bytes, bytearray)):
            value = value.hex()
        self.command(f"REGSET {key}\t{esc(name)}\t{kind}\t{esc(str(value))}")

    def reg_delete(self, key, name):
        self.command(f"REGDEL {key}\t{esc(name)}")

    def reg_delete_key(self, key):
        self.command(f"REGDELKEY {key}")

    def shot(self):
        """(width, height, raw RGB565 pixels) of the device screen."""
        size, width, height, fmt = self.command("SHOT").split()
        size, width, height = int(size), int(width), int(height)
        data = self.rfile.read(size)
        if len(data) != size:
            raise ConnectionError("connection lost during screenshot")
        if fmt != "rle565":
            raise RuntimeError(f"unknown screenshot format {fmt}")
        return width, height, rle565_decode(data, width, height)

    def tap(self, x, y):
        self.command(f"TAP {int(x)} {int(y)}")

    def key(self, *codes):
        self.command("KEY " + " ".join(str(c) for c in codes))

    def text(self, t):
        self.command(f"TEXT {t}")

    def led(self, number, state):
        self.command(f"LED {number} {state}")


def main():
    ap = argparse.ArgumentParser(description="Transfer files to/from an MC55A over Wi-Fi.")
    if len(sys.argv) == 3 and sys.argv[1] == "--forget":
        print("Forgot the key for " + sys.argv[2] if forget_device(sys.argv[2])
              else "No key remembered for " + sys.argv[2])
        return
    ap.add_argument("host", help="device IP address (shown on the device screen)")
    ap.add_argument("pin", help="PIN shown on the device screen")
    ap.add_argument("--port", type=int, default=PORT)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ls", help="list a folder")
    p.add_argument("path", nargs="?", default="/")

    p = sub.add_parser("get", help="download a file")
    p.add_argument("remote")
    p.add_argument("local", nargs="?")

    p = sub.add_parser("put", help="upload a file")
    p.add_argument("local")
    p.add_argument("remote", nargs="?", default="/My Documents/",
                   help="destination path, or a folder ending in /")

    p = sub.add_parser("rm", help="delete a file or empty folder")
    p.add_argument("remote")

    p = sub.add_parser("mkdir", help="create a folder")
    p.add_argument("remote")

    sub.add_parser("info", help="battery, memory, storage, screen, LEDs")
    sub.add_parser("ps", help="list running programs")

    p = sub.add_parser("kill", help="end a program (process id from ps)")
    p.add_argument("pid")

    p = sub.add_parser("run", help="start a program or open a document")
    p.add_argument("remote")
    p.add_argument("args", nargs="?", default="")

    p = sub.add_parser("shot", help="save a screenshot")
    p.add_argument("local", nargs="?", default="screen.bmp", help=".bmp, or .png if PySide6/Pillow is installed")

    p = sub.add_parser("tap", help="tap the screen at x y (pixels)")
    p.add_argument("x", type=int)
    p.add_argument("y", type=int)

    p = sub.add_parser("key", help="press keys: enter back tab esc up down left right softleft softright, or a number")
    p.add_argument("keys", nargs="+")

    p = sub.add_parser("text", help="type text into the focused window")
    p.add_argument("text")

    p = sub.add_parser("reg", help="list a registry key, e.g. HKLM/Software")
    p.add_argument("key")

    p = sub.add_parser("regset", help="set a registry value")
    p.add_argument("key")
    p.add_argument("name", help='value name ("" for the default value)')
    p.add_argument("type", choices=["sz", "dword", "multi", "binary"])
    p.add_argument("value", help="dword: number or 0x..; multi: items separated by ;; binary: hex")

    p = sub.add_parser("regdel", help="delete a registry value")
    p.add_argument("key")
    p.add_argument("name")

    p = sub.add_parser("regdelkey", help="delete a registry key and everything under it")
    p.add_argument("key")

    p = sub.add_parser("led", help="set an LED: 0 off, 1 on, 2 blink (info shows how many)")
    p.add_argument("number", type=int)
    p.add_argument("state", type=int, choices=[0, 1, 2])

    args = ap.parse_args()

    try:
        dev = Device(args.host, args.pin, args.port)
    except (OSError, RuntimeError) as e:
        sys.exit(f"Could not connect: {e}")

    try:
        if args.cmd == "ls":
            for kind, size, name in dev.ls(dev_path(args.path)):
                if kind == "D":
                    print(f"{'<DIR>':>12}  {name}")
                else:
                    print(f"{size:>12,}  {name}")

        elif args.cmd == "get":
            remote = dev_path(args.remote)
            local = args.local or remote.rsplit("\\", 1)[-1]
            dev.get(remote, local, lambda d, t: progress(d, t, "Downloading"))
            print(f"\nSaved to {local}")

        elif args.cmd == "put":
            remote = dev_path(args.remote)
            if remote.endswith("\\"):
                remote += os.path.basename(args.local)
            dev.put(args.local, remote, lambda d, t: progress(d, t, "Uploading"))
            print(f"\nUploaded to {remote}")

        elif args.cmd == "rm":
            dev.command(f"DEL {dev_path(args.remote)}")
            print("Deleted")

        elif args.cmd == "mkdir":
            dev.command(f"MKDIR {dev_path(args.remote)}")
            print("Created")

        elif args.cmd == "info":
            print("\n".join(dev.info()))

        elif args.cmd == "ps":
            print(f"{'PID':>10}  {'Thr':>3}  Program")
            for pid, threads, exe in sorted(dev.ps(), key=lambda p: p[2].lower()):
                print(f"{pid:#010x}  {threads:>3}  {exe}")

        elif args.cmd == "kill":
            dev.kill(int(args.pid, 0))
            print("Ended")

        elif args.cmd == "run":
            pid = dev.run(dev_path(args.remote), args.args)
            print(f"Started (pid {pid:#010x})" if pid else "Started")

        elif args.cmd == "shot":
            w, h, pixels = dev.shot()
            save_screenshot(args.local, w, h, pixels)
            print(f"Saved {w}x{h} screenshot to {args.local}")

        elif args.cmd == "tap":
            dev.tap(args.x, args.y)

        elif args.cmd == "key":
            dev.key(*[key_code(k) for k in args.keys])

        elif args.cmd == "text":
            dev.text(args.text)

        elif args.cmd == "reg":
            keys, values = dev.reg_list(reg_key(args.key))
            for k in keys:
                print(f"[{k}]")
            for kind, name, value in values:
                if kind == "binary":
                    value = value.hex(" ")
                elif kind == "dword":
                    value = f"{value} ({value:#x})"
                elif kind == "multi":
                    value = " ; ".join(value)
                print(f"{name or '(Default)'} = {kind}: {value}")

        elif args.cmd == "regset":
            value = args.value.split(";") if args.type == "multi" else args.value
            dev.reg_set(reg_key(args.key), args.name, args.type, value)
            print("Set")

        elif args.cmd == "regdel":
            dev.reg_delete(reg_key(args.key), args.name)
            print("Deleted")

        elif args.cmd == "regdelkey":
            dev.reg_delete_key(reg_key(args.key))
            print("Deleted")

        elif args.cmd == "led":
            dev.led(args.number, args.state)

    except (OSError, RuntimeError, ConnectionError) as e:
        sys.exit(f"\nError: {e}")
    finally:
        dev.close()


def save_screenshot(path, width, height, pixels):
    if path.lower().endswith(".bmp"):
        with open(path, "wb") as f:
            f.write(bmp565(pixels, width, height))
        return
    try:
        from PySide6.QtGui import QImage
        img = QImage(pixels, width, height, width * 2, QImage.Format_RGB16)
        if not img.save(path):
            raise RuntimeError(f"couldn't save {path}")
        return
    except ImportError:
        pass
    try:
        from PIL import Image
        Image.frombytes("RGB", (width, height), pixels, "raw", "BGR;16").save(path)
    except ImportError:
        raise RuntimeError("saving that format needs PySide6 or Pillow; use a .bmp name instead")


if __name__ == "__main__":
    main()
