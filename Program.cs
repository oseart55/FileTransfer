// MC55FileServer - simple Wi-Fi file server for Windows Mobile / Embedded Handheld
// Target: .NET Compact Framework 3.5 (Visual Studio 2008 Smart Device project)
//
// Protocol (TLS 1.3 on TCP port 5050 - see TlsStream.cs - then UTF-8 text lines ending in \n):
//   AUTH <pin>            -> OK | ERR            (must be first command)
//   LIST <path>           -> OK <count>, then <count> lines: "D 0 <name>" or "F <size> <name>"
//   GET <path>            -> OK <size>, then <size> raw bytes
//   PUT <size> <path>     (client then sends <size> raw bytes) -> OK | ERR
//   DEL <path>            -> OK | ERR            (files, or empty folders)
//   MKDIR <path>          -> OK | ERR
//   PING                  -> OK                  (keepalive)
//   QUIT                 -> closes connection

using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace MC55FileServer
{
    static class Program
    {
        [MTAThread]
        static void Main()
        {
            Application.Run(new MainForm());
        }
    }

    public partial class MainForm : Form
    {
        const int Port = 5050;
        const int BufferSize = 32768;

        [DllImport("coredll.dll")]
        static extern void SystemIdleTimerReset();

        delegate void LogDelegate(string msg);

        TcpListener listener;
        Thread serverThread;
        volatile bool running;
        string pin;
        string keyFingerprint;   // null: TLS couldn't start, so the server stays closed
        string tlsError;

        Label infoLabel;
        TextBox logBox;
        Button exitButton;
        System.Windows.Forms.Timer keepAwakeTimer;

        public MainForm()
        {
            Text = "File Server";
            MinimizeBox = false; // makes the title-bar button close the app instead of hiding it

            // Positioned by LayoutControls rather than docking: the Compact Framework
            // docks in a different order than the desktop, which let the log box
            // cover the top of the label.
            infoLabel = new Label();
            Controls.Add(infoLabel);

            logBox = new TextBox();
            logBox.Multiline = true;
            logBox.ReadOnly = true;
            logBox.ScrollBars = ScrollBars.Vertical;
            Controls.Add(logBox);

            exitButton = new Button();
            exitButton.Text = "Stop && Exit";
            exitButton.Click += new EventHandler(OnExitClick);
            Controls.Add(exitButton);

            // Keep the device from suspending (and dropping Wi-Fi) while the server is open.
            keepAwakeTimer = new System.Windows.Forms.Timer();
            keepAwakeTimer.Interval = 20000;
            keepAwakeTimer.Tick += new EventHandler(OnKeepAwake);
            keepAwakeTimer.Enabled = true;

            pin = new Random().Next(1000, 10000).ToString();

            // Every connection is TLS 1.3 with the device's own key (made on first run,
            // kept in the app folder). The PC checks the key's fingerprint against the
            // one shown here the first time it connects, and remembers it after that.
            try { keyFingerprint = FsTls.Init(AppFolder()); }
            catch (Exception ex) { tlsError = ErrorText(ex); }

            if (keyFingerprint != null)
                infoLabel.Text = "IP: " + GetLocalIPs() + "\r\nPort: " + Port + "\r\nPIN: " + pin +
                    "\r\nKey: " + FsTls.Short(keyFingerprint);
            else
                infoLabel.Text = "Encryption failed to start, so the server is closed.\r\n" +
                    "Reinstall File Server (FsTls.dll is needed).";
            LayoutControls();

            running = true;
            if (keyFingerprint == null)
            {
                Log("Encryption error: " + tlsError);
                return;
            }
            serverThread = new Thread(new ThreadStart(ServerLoop));
            serverThread.IsBackground = true;
            serverThread.Start();
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            LayoutControls();
        }

        // Label on top sized to its text, button on the bottom, log box in between.
        void LayoutControls()
        {
            if (infoLabel == null || exitButton == null || logBox == null) return;
            int w = ClientSize.Width, h = ClientSize.Height;
            if (w <= 0 || h <= 0) return;

            float dpi = 96;
            int textH = 0;
            using (System.Drawing.Graphics g = CreateGraphics())
            {
                dpi = g.DpiY;
                string t = infoLabel.Text;
                if (t == null || t.Length == 0) t = "X";
                textH = (int)g.MeasureString(t, infoLabel.Font).Height;
            }
            int pad = (int)(4 * dpi / 96);
            int labelH = textH + pad * 2;
            int buttonH = (int)(36 * dpi / 96);

            infoLabel.Bounds = new System.Drawing.Rectangle(pad, pad, w - pad * 2, labelH - pad);
            exitButton.Bounds = new System.Drawing.Rectangle(0, h - buttonH, w, buttonH);
            int logTop = labelH + pad;
            logBox.Bounds = new System.Drawing.Rectangle(0, logTop, w, Math.Max(0, h - buttonH - logTop));
        }

        void OnKeepAwake(object sender, EventArgs e)
        {
            try { SystemIdleTimerReset(); } catch { }
        }

        void OnExitClick(object sender, EventArgs e)
        {
            Close();
        }

        protected override void OnClosing(System.ComponentModel.CancelEventArgs e)
        {
            running = false;
            keepAwakeTimer.Enabled = false;
            try { if (listener != null) listener.Stop(); } catch { }
            base.OnClosing(e);
        }

        static string AppFolder()
        {
            string exe = System.Reflection.Assembly.GetExecutingAssembly().GetName().CodeBase;
            if (exe.StartsWith("file:///")) exe = exe.Substring(8).Replace('/', '\\');
            return Path.GetDirectoryName(exe);
        }

        static string GetLocalIPs()
        {
            StringBuilder sb = new StringBuilder();
            try
            {
                foreach (IPAddress a in Dns.GetHostEntry(Dns.GetHostName()).AddressList)
                {
                    if (a.AddressFamily == AddressFamily.InterNetwork && !IPAddress.IsLoopback(a))
                    {
                        if (sb.Length > 0) sb.Append(", ");
                        sb.Append(a.ToString());
                    }
                }
            }
            catch { }
            return sb.Length > 0 ? sb.ToString() : "(no network - check Wi-Fi)";
        }

        // ---------- logging (thread-safe) ----------

        void Log(string msg)
        {
            if (!running) return;
            try { logBox.BeginInvoke(new LogDelegate(AppendLog), new object[] { msg }); }
            catch { }
        }

        void AppendLog(string msg)
        {
            string text = logBox.Text + DateTime.Now.ToString("HH:mm:ss") + " " + msg + "\r\n";
            if (text.Length > 8000) text = text.Substring(text.Length - 6000);
            logBox.Text = text;
            logBox.SelectionStart = text.Length;
            logBox.ScrollToCaret();
        }

        // ---------- server ----------

        void ServerLoop()
        {
            try
            {
                listener = new TcpListener(IPAddress.Any, Port);
                listener.Start();
                Log("Listening on port " + Port);
                while (running)
                {
                    TcpClient client = listener.AcceptTcpClient();
                    HandleClient(client); // one client at a time keeps things simple
                }
            }
            catch (Exception ex)
            {
                if (running) Log("Server error: " + ErrorText(ex));
            }
        }

        void HandleClient(TcpClient client)
        {
            Log("Client connected");
            Stream s = null;
            try
            {
                // Drop clients that go silent for 5 minutes (e.g. PC lost Wi-Fi),
                // otherwise this single-client server would never accept again.
                try
                {
                    client.Client.SetSocketOption(SocketOptionLevel.Socket,
                        SocketOptionName.ReceiveTimeout, 300000);
                }
                catch { }
                // ...and ones that stop reading mid-download, or a stalled Write
                // would block this thread (and every later client) forever.
                try
                {
                    client.Client.SetSocketOption(SocketOptionLevel.Socket,
                        SocketOptionName.SendTimeout, 60000);
                }
                catch { }

                // TLS handshake before anything else; a PC that doesn't speak TLS
                // (an old mc55.py) gets an alert and is dropped.
                try { client.Client.Blocking = true; } catch { }   // FsTls expects a blocking socket
                s = new TlsStream(client.Client);
                bool authed = false;

                while (running)
                {
                    string line = ReadLine(s);
                    if (line == null) break;

                    string cmd = line, arg = "";
                    int sp = line.IndexOf(' ');
                    if (sp >= 0) { cmd = line.Substring(0, sp); arg = line.Substring(sp + 1); }
                    cmd = cmd.ToUpper();

                    if (!authed)
                    {
                        if (cmd == "AUTH" && arg == pin) { authed = true; Send(s, "OK"); continue; }
                        Send(s, "ERR wrong PIN");
                        Log("Rejected: wrong PIN");
                        break;
                    }

                    if (cmd == "LIST") DoList(s, arg);
                    else if (cmd == "GET") DoGet(s, arg);
                    else if (cmd == "PUT") DoPut(s, arg);
                    else if (cmd == "DEL") DoDelete(s, arg);
                    else if (cmd == "MKDIR") DoMkdir(s, arg);
                    else if (cmd == "PING") Send(s, "OK");
                    else if (cmd == "QUIT") break;
                    else if (!DoRemote(s, cmd, arg)) Send(s, "ERR unknown command");
                }
            }
            catch (Exception ex)
            {
                Log("Connection error: " + ErrorText(ex));
            }
            finally
            {
                try { if (s != null) s.Close(); } catch { }
                try { client.Close(); } catch { }
                Log("Client disconnected");
            }
        }

        void DoList(Stream s, string path)
        {
            if (path.Length == 0) path = "\\";
            StringBuilder sb = new StringBuilder();
            int count = 0;
            try
            {
                foreach (string d in Directory.GetDirectories(path))
                {
                    sb.Append("D 0 ").Append(Path.GetFileName(d)).Append('\n');
                    count++;
                }
                foreach (string f in Directory.GetFiles(path))
                {
                    sb.Append("F ").Append(new FileInfo(f).Length).Append(' ').Append(Path.GetFileName(f)).Append('\n');
                    count++;
                }
            }
            catch (Exception ex)
            {
                Send(s, "ERR " + ErrorText(ex));
                return;
            }
            Send(s, "OK " + count);
            WriteRaw(s, sb.ToString());
        }

        void DoGet(Stream s, string path)
        {
            FileStream fs;
            try { fs = new FileStream(path, FileMode.Open, FileAccess.Read); }
            catch (Exception ex) { Send(s, "ERR " + ErrorText(ex)); return; }

            using (fs)
            {
                long size = fs.Length;
                Send(s, "OK " + size);
                byte[] buf = new byte[BufferSize];
                int n;
                while ((n = fs.Read(buf, 0, buf.Length)) > 0)
                    s.Write(buf, 0, n);
                Log("Sent " + path + " (" + size + " bytes)");
            }
        }

        void DoPut(Stream s, string arg)
        {
            int sp = arg.IndexOf(' ');
            if (sp <= 0) throw new IOException("bad PUT header");
            long size = long.Parse(arg.Substring(0, sp));
            if (size < 0) throw new IOException("bad PUT size");
            string path = arg.Substring(sp + 1);

            // Write to <name>.part and only replace the real file once every byte
            // has arrived, so a dropped connection never costs you the old copy.
            string part = path + ".part";
            FileStream fs = null;
            string openError = null;
            try { fs = new FileStream(part, FileMode.Create, FileAccess.Write); }
            catch (Exception ex) { openError = ErrorText(ex); }

            // Always consume the incoming bytes so the stream stays in sync, even if we can't save them.
            byte[] buf = new byte[BufferSize];
            long remaining = size;
            string writeError = null;
            try
            {
                while (remaining > 0)
                {
                    int n = s.Read(buf, 0, (int)Math.Min(buf.Length, remaining));
                    if (n <= 0) throw new IOException("connection lost during upload");
                    if (fs != null)
                    {
                        try { fs.Write(buf, 0, n); }
                        catch (Exception ex)              // e.g. the card is full: keep reading, report it after
                        {
                            writeError = ErrorText(ex);
                            fs.Close(); fs = null;
                            try { File.Delete(part); } catch { }
                        }
                    }
                    remaining -= n;
                }
            }
            catch
            {
                if (fs != null) { fs.Close(); fs = null; }
                try { File.Delete(part); } catch { }
                throw;
            }
            if (fs != null) fs.Close();

            if (openError != null) { Send(s, "ERR " + openError); return; }
            if (writeError != null) { Send(s, "ERR " + writeError); return; }
            try
            {
                if (File.Exists(path)) File.Delete(path);
                File.Move(part, path);
            }
            catch (Exception ex)
            {
                Send(s, "ERR saved as " + Path.GetFileName(part) + " but couldn't replace the file: " + ErrorText(ex));
                return;
            }
            Send(s, "OK");
            Log("Received " + path + " (" + size + " bytes)");
        }

        void DoDelete(Stream s, string path)
        {
            try
            {
                if (Directory.Exists(path)) Directory.Delete(path);
                else if (File.Exists(path)) File.Delete(path);
                else { Send(s, "ERR not found"); return; }
            }
            catch (Exception ex) { Send(s, "ERR " + ErrorText(ex)); return; }
            Send(s, "OK");
            Log("Deleted " + path);
        }

        void DoMkdir(Stream s, string path)
        {
            try { Directory.CreateDirectory(path); }
            catch (Exception ex) { Send(s, "ERR " + ErrorText(ex)); return; }
            Send(s, "OK");
        }

        // ---------- helpers ----------

        // The Compact Framework often leaves Message empty (its message texts are
        // an optional download), so always include the exception's type.
        static string ErrorText(Exception ex)
        {
            string m = ex.Message;
            string t = ex.GetType().Name;
            return m == null || m.Length == 0 ? t : t + ": " + m;
        }

        static string ReadLine(Stream s)
        {
            MemoryStream ms = new MemoryStream();
            while (true)
            {
                int b = s.ReadByte();
                if (b < 0) return null;            // connection closed
                if (b == '\n') break;
                if (b != '\r') ms.WriteByte((byte)b);
                if (ms.Length > 4096) throw new IOException("command line too long");
            }
            byte[] bytes = ms.ToArray();
            return Encoding.UTF8.GetString(bytes, 0, bytes.Length);
        }

        static void Send(Stream s, string line)
        {
            WriteRaw(s, line + "\n");
        }

        static void WriteRaw(Stream s, string text)
        {
            byte[] bytes = Encoding.UTF8.GetBytes(text);
            s.Write(bytes, 0, bytes.Length);
        }
    }
}
