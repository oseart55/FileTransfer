# File Server

Move files between a PC and an MC55A (or any Windows Mobile 6.x device with
.NET CF 3.5) over Wi-Fi.

- **On the device:** `FileServer.exe` (this Visual Studio 2008 project). It shows
  the device's IP address, port 5050 and a new 4-digit PIN each time it starts,
  and keeps the device awake while it's open. Install it from **App Store**.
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

It's meant for your own network: the connection isn't encrypted, and anyone
with the PIN can read and change any file on the device, change its registry and
control its screen. Close the app when
you're done.

## Building and releasing

1. Open `FileTransfer.sln` in Visual Studio 2008 and build **Release**.
2. Bump `AssemblyVersion` in `Properties\AssemblyInfo.cs` for each new release,
   rebuild, then run `release.bat "what changed"`. The first run creates the
   GitHub repository and pushes the source.

## Protocol

TCP port 5050, UTF-8 lines ending in `\n` (see the top of `Program.cs`):
`AUTH <pin>`, `LIST <path>`, `GET <path>`, `PUT <size> <path>`, `DEL <path>`,
`MKDIR <path>`, `PING`, `QUIT`, plus the remote commands described at the top
of `Remote.cs`. Replies are `OK ...` or `ERR <reason>`.
Uploads are written to `<name>.part` and only replace the file once complete.
