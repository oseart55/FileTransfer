#!/usr/bin/env python3
"""PC client for MC55FileServer (Wi-Fi file transfer to a Windows Mobile device).

Usage examples (forward slashes are converted to device backslashes):
  python mc55.py 192.168.1.50 1234 ls
  python mc55.py 192.168.1.50 1234 ls "/Storage Card"
  python mc55.py 192.168.1.50 1234 get "/My Documents/data.csv"
  python mc55.py 192.168.1.50 1234 put report.txt "/Storage Card/"
  python mc55.py 192.168.1.50 1234 rm "/Storage Card/old.txt"
  python mc55.py 192.168.1.50 1234 mkdir "/Storage Card/backup"
"""
import argparse
import os
import socket
import sys

PORT = 5050
CHUNK = 32768


def dev_path(p):
    """Convert a user-supplied path to a Windows Mobile path."""
    p = p.replace("/", "\\")
    if not p.startswith("\\"):
        p = "\\" + p
    return p


def progress(done, total, label):
    if total:
        pct = done * 100 // total
        sys.stdout.write(f"\r{label}: {done:,}/{total:,} bytes ({pct}%)")
    else:
        sys.stdout.write(f"\r{label}: {done:,} bytes")
    sys.stdout.flush()


class Device:
    def __init__(self, host, pin, port=PORT):
        self.sock = socket.create_connection((host, port), timeout=30)
        self.rfile = self.sock.makefile("rb")
        try:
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


def main():
    ap = argparse.ArgumentParser(description="Transfer files to/from an MC55A over Wi-Fi.")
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

    except (OSError, RuntimeError, ConnectionError) as e:
        sys.exit(f"\nError: {e}")
    finally:
        dev.close()


if __name__ == "__main__":
    main()
