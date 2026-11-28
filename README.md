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

It's meant for your own network: the connection isn't encrypted, and anyone
with the PIN can read and change any file on the device. Close the app when
you're done.

## Building and releasing

1. Open `FileTransfer.sln` in Visual Studio 2008 and build **Release**.
2. Bump `AssemblyVersion` in `Properties\AssemblyInfo.cs` for each new release,
   rebuild, then run `release.bat "what changed"`. The first run creates the
   GitHub repository and pushes the source.

## Protocol

TCP port 5050, UTF-8 lines ending in `\n` (see the top of `Program.cs`):
`AUTH <pin>`, `LIST <path>`, `GET <path>`, `PUT <size> <path>`, `DEL <path>`,
`MKDIR <path>`, `PING`, `QUIT`. Replies are `OK ...` or `ERR <reason>`.
Uploads are written to `<name>.part` and only replace the file once complete.
