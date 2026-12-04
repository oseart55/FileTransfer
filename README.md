# File Server

Move files between a PC and an MC55A (or any Windows Mobile 6.x device with
.NET CF 3.5) over Wi-Fi.

- **On the device:** `FileServer.exe` (this Visual Studio 2008 project). It shows
  the device's IP address, port 5050, a new 4-digit PIN each time it starts and
  its key fingerprint, and keeps the device awake while it's open. Install it from **App Store**.
- **On the PC:** `mc55_gui.py`, a drag-and-drop file manager
  (`pip install PySide6`), or `mc55.py` from the command line:
  ```
  python mc55.py 192.168.1.50 1234 ls "/Storage Card"
  python mc55.py 192.168.1.50 1234 get "/My Documents/data.csv"
  python mc55.py 192.168.1.50 1234 put report.txt "/Storage Card/"
  ```

## Remote control (File Server 1.1+)

**Remote…** in the PC app opens a window with four tabs:

- **Screen:** the device's screen, live if you tick *Live*. Click the picture to
  tap, use the buttons for soft keys, arrows and Enter, or type into the box to
  send text.
- **Programs:** what's running, with *End program* and *Run…*.
- **Registry:** browse, edit, add and delete keys and values. Changes are
  flushed to the device's registry file straight away.
- **Device:** battery, memory, storage, screen size and LED count, plus a
  *Test LED* control to find out which LED number is which light.

The same things work from the command line, e.g. `mc55.py <ip> <pin> shot screen.bmp`,
`ps`, `kill`, `run`, `tap`, `key`, `text`, `reg`, `regset`, `regdel`, `info`, `led`
(see the top of `mc55.py`).

## Encryption (File Server 1.2+)

Every connection is TLS 1.3 (ChaCha20-Poly1305), with no unencrypted fallback,
so files, screenshots and the PIN can't be read off the network.

- On first run File Server makes its own ECDSA P-256 key and a self-signed
  certificate (`fileserver.key`, `fileserver.crt` in its folder; App Store
  leaves them alone on updates). The screen shows its fingerprint, e.g.
  `Key: 4F2A-91C7-0B3E-55D1`.
- The first time the PC connects to a device it shows that fingerprint and asks
  you to compare it with the screen. It remembers the key after that (in
  `~/.mc55_known_devices.json`, by key, so a new IP address doesn't matter) and
  refuses a device whose key doesn't match. The PIN is only sent once the key is
  trusted, so a fake "device" can't collect it.
- Reinstalled File Server, or deleted its key? It makes a new one, and the PC
  warns that the key changed. Forget the old one with
  `python mc55.py --forget 192.168.1.50`, or choose *Trust the new key* in the PC app.
- File Server 1.2 and the 1.2 PC scripts only talk to each other: update both.

Anyone with the PIN can still read and change any file on the device, change
its registry and control its screen, so close the app when you're done.

## Building and releasing

1. Open `FileTransfer.sln` in Visual Studio 2008 and build **Release**. The
   solution has two projects: `FsTls` (C, the TLS library `FsTls.dll`, built
   from the wolfSSL sources in `..\CeTls\third_party\wolfssl`) and
   `FileServer`, which copies `FsTls.dll` next to `FileServer.exe`.
   `FsTls\test\run.sh` tests FsTls and `mc55.py` on Linux.
2. Bump `AssemblyVersion` in `Properties\AssemblyInfo.cs` for each new release,
   rebuild, then run `release.bat "what changed"`. The first run creates the
   GitHub repository and pushes the source.

## Protocol

TLS 1.3 on TCP port 5050, then UTF-8 lines ending in `\n` (see the top of `Program.cs`):
`AUTH <pin>`, `LIST <path>`, `GET <path>`, `PUT <size> <path>`, `DEL <path>`,
`MKDIR <path>`, `PING`, `QUIT`, plus the remote commands described at the top
of `Remote.cs`. Replies are `OK ...` or `ERR <reason>`.
Uploads are written to `<name>.part` and only replace the file once complete.
