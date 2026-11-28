// Remote-admin commands for File Server (same connection and PIN as the file commands).
//
//   INFO                      -> OK <n>, then n lines "name: value"
//   PS                        -> OK <n>, then n lines "<pid>\t<threads>\t<exe>"
//   KILL <pid>                -> OK | ERR
//   RUN <path>[\t<args>]      -> OK <pid>       (pid 0 when the shell opened a document)
//   REGLIST <key>             -> OK <n>, then n lines "K\t<subkey>" or "V\t<type>\t<name>\t<value>"
//   REGSET <key>\t<name>\t<type>\t<value>   type: sz | dword | multi | binary   -> OK | ERR
//   REGDEL <key>\t<name>      -> OK | ERR       (deletes one value)
//   REGDELKEY <key>           -> OK | ERR       (deletes a key and everything under it)
//   SHOT                      -> OK <size> <width> <height> rle565, then <size> bytes
//   TAP <x> <y>               -> OK             (screen pixels)
//   KEY <vk> [<vk> ...]       -> OK             (virtual-key codes, pressed in order)
//   TEXT <text>               -> OK             (typed into the focused window)
//   LED <n> <0|1|2>           -> OK | ERR       (off / on / blink)
//
// Registry keys start with HKLM, HKCU, HKCR or HKU. In REGLIST and REGSET, names
// and values are escaped: % tab CR LF become %25 %09 %0D %0A; multi-strings are
// joined with LF (so %0A) and binary values are hex.
//
// SHOT's rle565 format is the screen as 16-bit RGB565 pixels (little-endian,
// top row first), as a series of chunks each starting with a 16-bit header:
// with the top bit set, the next pixel repeats (header & 0x7FFF) times;
// otherwise (header) literal pixels follow.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;
using Microsoft.Win32;

namespace MC55FileServer
{
    public partial class MainForm
    {
        // ---------- P/Invoke ----------

        [DllImport("toolhelp.dll", SetLastError = true)]
        static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint processId);
        [DllImport("toolhelp.dll")]
        static extern bool Process32First(IntPtr snapshot, byte[] entry);
        [DllImport("toolhelp.dll")]
        static extern bool Process32Next(IntPtr snapshot, byte[] entry);
        [DllImport("toolhelp.dll")]
        static extern bool CloseToolhelp32Snapshot(IntPtr snapshot);

        [DllImport("coredll.dll", SetLastError = true)]
        static extern IntPtr OpenProcess(uint access, bool inherit, uint processId);
        [DllImport("coredll.dll", SetLastError = true)]
        static extern bool TerminateProcess(IntPtr process, uint exitCode);
        [DllImport("coredll.dll")]
        static extern bool CloseHandle(IntPtr handle);

        [DllImport("coredll.dll")]
        static extern IntPtr GetDC(IntPtr hwnd);
        [DllImport("coredll.dll")]
        static extern int ReleaseDC(IntPtr hwnd, IntPtr hdc);
        [DllImport("coredll.dll")]
        static extern IntPtr CreateCompatibleDC(IntPtr hdc);
        [DllImport("coredll.dll")]
        static extern bool DeleteDC(IntPtr hdc);
        [DllImport("coredll.dll")]
        static extern IntPtr CreateDIBSection(IntPtr hdc, byte[] bmi, uint usage, out IntPtr bits,
                                              IntPtr section, uint offset);
        [DllImport("coredll.dll")]
        static extern IntPtr SelectObject(IntPtr hdc, IntPtr obj);
        [DllImport("coredll.dll")]
        static extern bool DeleteObject(IntPtr obj);
        [DllImport("coredll.dll")]
        static extern bool BitBlt(IntPtr dest, int x, int y, int w, int h, IntPtr src, int sx, int sy, uint rop);
        [DllImport("coredll.dll")]
        static extern int GetSystemMetrics(int index);

        [DllImport("coredll.dll")]
        static extern void mouse_event(uint flags, int dx, int dy, uint data, int extra);
        [DllImport("coredll.dll")]
        static extern void keybd_event(byte vk, byte scan, uint flags, int extra);
        [DllImport("coredll.dll")]
        static extern bool PostKeybdMessage(IntPtr hwnd, uint vk, uint keyStateFlags, uint chars,
                                            uint[] shiftStates, uint[] characters);

        [DllImport("coredll.dll")]
        static extern bool NLedGetDeviceInfo(uint infoId, ref uint count);
        [DllImport("coredll.dll")]
        static extern bool NLedSetDevice(uint infoId, int[] settings);

        [DllImport("coredll.dll")]
        static extern void GlobalMemoryStatus(int[] status);
        [DllImport("coredll.dll")]
        static extern bool GetSystemPowerStatusEx(byte[] status, bool update);
        [DllImport("coredll.dll")]
        static extern bool GetDiskFreeSpaceEx(string dir, out ulong freeToCaller, out ulong total, out ulong free);

        [DllImport("coredll.dll")]
        static extern int RegFlushKey(IntPtr key);

        static readonly IntPtr HKEY_CURRENT_USER = new IntPtr(unchecked((int)0x80000001));
        static readonly IntPtr HKEY_LOCAL_MACHINE = new IntPtr(unchecked((int)0x80000002));

        // ---------- dispatch ----------

        bool DoRemote(Stream s, string cmd, string arg)
        {
            try
            {
                if (cmd == "INFO") DoInfo(s);
                else if (cmd == "PS") DoPs(s);
                else if (cmd == "KILL") DoKill(s, arg);
                else if (cmd == "RUN") DoRun(s, arg);
                else if (cmd == "REGLIST") DoRegList(s, arg);
                else if (cmd == "REGSET") DoRegSet(s, arg);
                else if (cmd == "REGDEL") DoRegDel(s, arg);
                else if (cmd == "REGDELKEY") DoRegDelKey(s, arg);
                else if (cmd == "SHOT") DoShot(s);
                else if (cmd == "TAP") DoTap(s, arg);
                else if (cmd == "KEY") DoKey(s, arg);
                else if (cmd == "TEXT") DoText(s, arg);
                else if (cmd == "LED") DoLed(s, arg);
                else return false;
            }
            catch (IOException) { throw; }          // the connection itself failed
            catch (Exception ex) { Send(s, "ERR " + ErrorText(ex)); }
            return true;
        }

        static void SendLines(Stream s, List<string> lines)
        {
            StringBuilder sb = new StringBuilder();
            foreach (string l in lines) sb.Append(l).Append('\n');
            Send(s, "OK " + lines.Count);
            WriteRaw(s, sb.ToString());
        }

        // ---------- INFO ----------

        void DoInfo(Stream s)
        {
            List<string> lines = new List<string>();
            lines.Add("OS: " + Environment.OSVersion.ToString());
            lines.Add(".NET CF: " + Environment.Version.ToString());
            TimeSpan up = TimeSpan.FromMilliseconds((uint)Environment.TickCount);
            lines.Add("Uptime: " + (int)up.TotalDays + "d " + up.Hours + "h " + up.Minutes + "m");
            lines.Add("Screen: " + GetSystemMetrics(0) + "x" + GetSystemMetrics(1));

            try
            {
                int[] m = new int[8];
                m[0] = 32;
                GlobalMemoryStatus(m);
                lines.Add("Memory: " + MB((uint)m[3]) + " free of " + MB((uint)m[2]) + " (" + m[1] + "% used)");
            }
            catch (Exception) { }

            try
            {
                byte[] p = new byte[24];
                if (GetSystemPowerStatusEx(p, true))
                {
                    string pct = p[2] == 255 ? "unknown" : p[2] + "%";
                    lines.Add("Battery: " + pct + (p[0] == 1 ? " (charging/AC)" : ""));
                    if (p[14] != 255) lines.Add("Backup battery: " + p[14] + "%");
                }
            }
            catch (Exception) { }

            foreach (string dir in new string[] { "\\", "\\Storage Card", "\\Application", "\\Platform" })
            {
                try
                {
                    if (dir != "\\" && !Directory.Exists(dir)) continue;
                    ulong avail, total, free;
                    if (GetDiskFreeSpaceEx(dir, out avail, out total, out free))
                        lines.Add("Disk " + dir + ": " + MB(avail) + " free of " + MB(total));
                }
                catch (Exception) { }
            }

            try
            {
                uint leds = 0;
                if (NLedGetDeviceInfo(0, ref leds)) lines.Add("LEDs: " + leds + " (LED 0.." + ((int)leds - 1) + ")");
            }
            catch (Exception) { }

            SendLines(s, lines);
        }

        static string MB(ulong bytes)
        {
            return (bytes / (1024.0 * 1024.0)).ToString("0.0") + " MB";
        }

        // ---------- processes ----------

        void DoPs(Stream s)
        {
            const uint TH32CS_SNAPPROCESS = 2;
            const uint TH32CS_SNAPNOHEAPS = 0x40000000;   // much faster, and we don't need heaps
            IntPtr snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS | TH32CS_SNAPNOHEAPS, 0);
            if (snap == new IntPtr(-1)) snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
            if (snap == new IntPtr(-1)) { Send(s, "ERR couldn't list processes (" + Marshal.GetLastWin32Error() + ")"); return; }

            List<string> lines = new List<string>();
            try
            {
                // PROCESSENTRY32: 9 DWORDs, WCHAR szExeFile[260], 2 DWORDs = 564 bytes
                byte[] e = new byte[564];
                BitConverter.GetBytes(564).CopyTo(e, 0);
                bool ok = Process32First(snap, e);
                while (ok)
                {
                    uint pid = BitConverter.ToUInt32(e, 8);
                    uint threads = BitConverter.ToUInt32(e, 20);
                    string exe = Encoding.Unicode.GetString(e, 36, 520);
                    int nul = exe.IndexOf('\0');
                    if (nul >= 0) exe = exe.Substring(0, nul);
                    lines.Add(pid + "\t" + threads + "\t" + exe);
                    BitConverter.GetBytes(564).CopyTo(e, 0);
                    ok = Process32Next(snap, e);
                }
            }
            finally { CloseToolhelp32Snapshot(snap); }
            SendLines(s, lines);
        }

        void DoKill(Stream s, string arg)
        {
            uint pid = ParseUInt(arg.Trim());
            IntPtr h = OpenProcess(0, false, pid);
            if (h == IntPtr.Zero) { Send(s, "ERR no such process"); return; }
            try
            {
                if (!TerminateProcess(h, 1)) { Send(s, "ERR couldn't end it (" + Marshal.GetLastWin32Error() + ")"); return; }
            }
            finally { CloseHandle(h); }
            Send(s, "OK");
            Log("Ended process " + pid);
        }

        void DoRun(Stream s, string arg)
        {
            string path = arg, args = "";
            int tab = arg.IndexOf('\t');
            if (tab >= 0) { path = arg.Substring(0, tab); args = arg.Substring(tab + 1); }
            if (path.Length == 0) { Send(s, "ERR no program given"); return; }

            ProcessStartInfo psi = new ProcessStartInfo(path, args);
            psi.UseShellExecute = true;        // so documents open in their app too
            Process p = Process.Start(psi);
            uint pid = 0;
            if (p != null)
            {
                try { pid = (uint)p.Id; } catch (Exception) { }
                p.Dispose();
            }
            Send(s, "OK " + pid);
            Log("Started " + path + (args.Length > 0 ? " " + args : ""));
        }

        // ---------- registry ----------

        static RegistryKey OpenKey(string path, bool write, bool create)
        {
            path = path.Trim().Trim('\\');
            string root = path, rest = "";
            int bs = path.IndexOf('\\');
            if (bs >= 0) { root = path.Substring(0, bs); rest = path.Substring(bs + 1); }

            RegistryKey hive;
            switch (root.ToUpper())
            {
                case "HKLM": case "HKEY_LOCAL_MACHINE": hive = Registry.LocalMachine; break;
                case "HKCU": case "HKEY_CURRENT_USER": hive = Registry.CurrentUser; break;
                case "HKCR": case "HKEY_CLASSES_ROOT": hive = Registry.ClassesRoot; break;
                case "HKU": case "HKEY_USERS": hive = Registry.Users; break;
                default: throw new ArgumentException("key must start with HKLM, HKCU, HKCR or HKU");
            }
            if (rest.Length == 0) return hive;
            RegistryKey k = create ? hive.CreateSubKey(rest) : hive.OpenSubKey(rest, write);
            if (k == null) throw new ArgumentException("key not found");
            return k;
        }

        static void FlushRegistry()
        {
            // The CE registry is a hive file: flush so changes survive a reset.
            try { RegFlushKey(HKEY_LOCAL_MACHINE); } catch (Exception) { }
            try { RegFlushKey(HKEY_CURRENT_USER); } catch (Exception) { }
        }

        void DoRegList(Stream s, string arg)
        {
            List<string> lines = new List<string>();
            using (RegistryKey k = OpenKey(arg, false, false))
            {
                string[] subs = k.GetSubKeyNames();
                Array.Sort(subs, StringComparer.OrdinalIgnoreCase);
                foreach (string sub in subs) lines.Add("K\t" + Esc(sub));

                string[] names = k.GetValueNames();
                Array.Sort(names, StringComparer.OrdinalIgnoreCase);
                foreach (string name in names)
                {
                    object v = k.GetValue(name);
                    string type, text;
                    if (v is int) { type = "dword"; text = ((uint)(int)v).ToString(); }
                    else if (v is long) { type = "qword"; text = ((ulong)(long)v).ToString(); }
                    else if (v is string[]) { type = "multi"; text = string.Join("\n", (string[])v); }
                    else if (v is byte[]) { type = "binary"; text = Hex((byte[])v); }
                    else if (v == null) { type = "none"; text = ""; }
                    else { type = "sz"; text = v.ToString(); }
                    lines.Add("V\t" + type + "\t" + Esc(name) + "\t" + Esc(text));
                }
            }
            SendLines(s, lines);
        }

        void DoRegSet(Stream s, string arg)
        {
            string[] f = arg.Split('\t');
            if (f.Length != 4) { Send(s, "ERR expected key, name, type and value"); return; }
            string name = Unesc(f[1]), type = f[2].ToLower(), text = Unesc(f[3]);

            object value;
            if (type == "sz") value = text;
            else if (type == "dword") value = unchecked((int)ParseUInt(text));
            else if (type == "multi") value = text.Length == 0 ? new string[0] : text.Split('\n');
            else if (type == "binary") value = Unhex(text);
            else { Send(s, "ERR type must be sz, dword, multi or binary"); return; }

            using (RegistryKey k = OpenKey(f[0], true, true))
                k.SetValue(name, value);
            FlushRegistry();
            Send(s, "OK");
            Log("Registry: set " + f[0] + " " + (name.Length == 0 ? "(Default)" : name));
        }

        void DoRegDel(Stream s, string arg)
        {
            int tab = arg.IndexOf('\t');
            if (tab < 0) { Send(s, "ERR expected key and value name"); return; }
            string name = Unesc(arg.Substring(tab + 1));
            using (RegistryKey k = OpenKey(arg.Substring(0, tab), true, false))
                k.DeleteValue(name, true);
            FlushRegistry();
            Send(s, "OK");
            Log("Registry: deleted value " + name);
        }

        void DoRegDelKey(Stream s, string arg)
        {
            string path = arg.Trim().Trim('\\');
            int bs = path.LastIndexOf('\\');
            if (bs < 0) { Send(s, "ERR can't delete a whole hive"); return; }
            using (RegistryKey parent = OpenKey(path.Substring(0, bs), true, false))
                parent.DeleteSubKeyTree(path.Substring(bs + 1));
            FlushRegistry();
            Send(s, "OK");
            Log("Registry: deleted key " + path);
        }

        static string Esc(string t)
        {
            return t.Replace("%", "%25").Replace("\t", "%09").Replace("\r", "%0D").Replace("\n", "%0A");
        }

        static string Unesc(string t)
        {
            return t.Replace("%0A", "\n").Replace("%0a", "\n").Replace("%0D", "\r").Replace("%0d", "\r")
                    .Replace("%09", "\t").Replace("%25", "%");
        }

        static string Hex(byte[] b)
        {
            StringBuilder sb = new StringBuilder(b.Length * 2);
            foreach (byte x in b) sb.Append(x.ToString("x2"));
            return sb.ToString();
        }

        static byte[] Unhex(string t)
        {
            t = t.Replace(" ", "").Replace(",", "");
            if (t.Length % 2 != 0) throw new ArgumentException("odd number of hex digits");
            byte[] b = new byte[t.Length / 2];
            for (int i = 0; i < b.Length; i++)
                b[i] = byte.Parse(t.Substring(i * 2, 2), System.Globalization.NumberStyles.HexNumber);
            return b;
        }

        static uint ParseUInt(string t)
        {
            t = t.Trim();
            if (t.StartsWith("0x") || t.StartsWith("0X"))
                return uint.Parse(t.Substring(2), System.Globalization.NumberStyles.HexNumber);
            return uint.Parse(t);
        }

        // ---------- screen ----------

        void DoShot(Stream s)
        {
            int w = GetSystemMetrics(0), h = GetSystemMetrics(1);   // SM_CXSCREEN, SM_CYSCREEN

            // A top-down 16-bit RGB565 DIB section, so the pixels can be read directly.
            byte[] bmi = new byte[52];
            BitConverter.GetBytes(40).CopyTo(bmi, 0);          // biSize
            BitConverter.GetBytes(w).CopyTo(bmi, 4);           // biWidth
            BitConverter.GetBytes(-h).CopyTo(bmi, 8);          // biHeight (negative = top-down)
            BitConverter.GetBytes((short)1).CopyTo(bmi, 12);   // biPlanes
            BitConverter.GetBytes((short)16).CopyTo(bmi, 14);  // biBitCount
            BitConverter.GetBytes(3).CopyTo(bmi, 16);          // BI_BITFIELDS
            BitConverter.GetBytes(0xF800).CopyTo(bmi, 40);
            BitConverter.GetBytes(0x07E0).CopyTo(bmi, 44);
            BitConverter.GetBytes(0x001F).CopyTo(bmi, 48);

            short[] px = new short[w * h];
            IntPtr screen = GetDC(IntPtr.Zero);
            IntPtr mem = IntPtr.Zero, dib = IntPtr.Zero, old = IntPtr.Zero;
            try
            {
                mem = CreateCompatibleDC(screen);
                IntPtr bits;
                dib = CreateDIBSection(screen, bmi, 0, out bits, IntPtr.Zero, 0);
                if (mem == IntPtr.Zero || dib == IntPtr.Zero || bits == IntPtr.Zero)
                {
                    Send(s, "ERR couldn't capture the screen");
                    return;
                }
                old = SelectObject(mem, dib);
                BitBlt(mem, 0, 0, w, h, screen, 0, 0, 0x00CC0020);   // SRCCOPY
                int stride = (w * 2 + 3) & ~3;
                if (stride == w * 2) Marshal.Copy(bits, px, 0, w * h);
                else
                    for (int y = 0; y < h; y++)
                        Marshal.Copy(new IntPtr(bits.ToInt32() + y * stride), px, y * w, w);
            }
            finally
            {
                if (old != IntPtr.Zero) SelectObject(mem, old);
                if (dib != IntPtr.Zero) DeleteObject(dib);
                if (mem != IntPtr.Zero) DeleteDC(mem);
                ReleaseDC(IntPtr.Zero, screen);
            }

            byte[] data = new byte[px.Length * 2 + (px.Length / 32767 + 2) * 4 + 16];
            int size = Rle565(px, data);
            Send(s, "OK " + size + " " + w + " " + h + " rle565");
            s.Write(data, 0, size);
        }

        // See the header comment for the format. Runs of 3+ equal pixels are
        // repeats; everything else goes out as literal chunks.
        static int Rle565(short[] px, byte[] o)
        {
            int n = px.Length, pos = 0, lit = 0, i = 0;
            while (i < n)
            {
                short v = px[i];
                int j = i + 1;
                while (j < n && px[j] == v && j - i < 32767) j++;
                if (j - i >= 3)
                {
                    pos = Literal(px, lit, i, o, pos);
                    int run = j - i;
                    o[pos++] = (byte)run; o[pos++] = (byte)((run >> 8) | 0x80);
                    o[pos++] = (byte)v; o[pos++] = (byte)(v >> 8);
                    lit = j;
                }
                i = j;
            }
            return Literal(px, lit, n, o, pos);
        }

        static int Literal(short[] px, int from, int to, byte[] o, int pos)
        {
            while (from < to)
            {
                int count = Math.Min(to - from, 32767);
                o[pos++] = (byte)count; o[pos++] = (byte)(count >> 8);
                for (int k = 0; k < count; k++)
                {
                    short v = px[from + k];
                    o[pos++] = (byte)v; o[pos++] = (byte)(v >> 8);
                }
                from += count;
            }
            return pos;
        }

        // ---------- input ----------

        void DoTap(Stream s, string arg)
        {
            string[] f = arg.Trim().Split(' ');
            if (f.Length < 2) { Send(s, "ERR expected x y"); return; }
            int x = int.Parse(f[0]), y = int.Parse(f[1]);
            int w = GetSystemMetrics(0), h = GetSystemMetrics(1);
            int ax = x * 65535 / Math.Max(1, w - 1), ay = y * 65535 / Math.Max(1, h - 1);
            const uint MOVE = 1, DOWN = 2, UP = 4, ABSOLUTE = 0x8000;
            mouse_event(MOVE | ABSOLUTE, ax, ay, 0, 0);
            mouse_event(DOWN | ABSOLUTE, ax, ay, 0, 0);
            System.Threading.Thread.Sleep(40);
            mouse_event(UP | ABSOLUTE, ax, ay, 0, 0);
            Send(s, "OK");
        }

        void DoKey(Stream s, string arg)
        {
            foreach (string part in arg.Trim().Split(' '))
            {
                if (part.Length == 0) continue;
                byte vk = (byte)ParseUInt(part);
                keybd_event(vk, 0, 0, 0);
                keybd_event(vk, 0, 2, 0);   // KEYEVENTF_KEYUP
            }
            Send(s, "OK");
        }

        void DoText(Stream s, string arg)
        {
            const uint KeyStateDownFlag = 0x0080, KeyStatePrevDownFlag = 0x0040, KeyShiftNoCharacterFlag = 0x10000;
            IntPtr focus = new IntPtr(-1);   // the window with the keyboard focus
            foreach (char c in arg)
            {
                uint[] ch = new uint[] { c };
                uint[] shift = new uint[] { 0 };
                PostKeybdMessage(focus, 0, KeyStateDownFlag, 1, shift, ch);
                PostKeybdMessage(focus, 0, KeyStatePrevDownFlag | KeyShiftNoCharacterFlag, 1, shift, ch);
            }
            Send(s, "OK");
        }

        // ---------- LEDs ----------

        void DoLed(Stream s, string arg)
        {
            string[] f = arg.Trim().Split(' ');
            if (f.Length < 2) { Send(s, "ERR expected LED number and 0 (off), 1 (on) or 2 (blink)"); return; }
            int[] info = new int[7];   // NLED_SETTINGS_INFO
            info[0] = (int)ParseUInt(f[0]);
            info[1] = int.Parse(f[1]);
            info[2] = 1000000;         // blink cycle, microseconds
            info[3] = 500000;          // on
            info[4] = 500000;          // off
            if (!NLedSetDevice(2, info)) { Send(s, "ERR no such LED"); return; }
            Send(s, "OK");
        }
    }
}
