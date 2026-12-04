// TlsStream.cs - File Server's encrypted connection (TLS 1.3 through FsTls.dll).
//
// FsTls.dll (built from FsTls\, wolfSSL inside) does the network and TLS work:
// it listens on the port and accepts PCs with its own Winsock sockets (the
// Compact Framework's Socket.Handle isn't a Winsock socket, so .NET sockets
// can't be handed to it). This wraps a session in a Stream so the command code
// reads and writes it like the old NetworkStream. There is no plaintext fallback: if TLS can't start, File
// Server doesn't accept connections at all.

using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace MC55FileServer
{
    static class FsTls
    {
        [DllImport("FsTls.dll")]
        static extern int FsTls_Init(string dir, byte[] fingerprint, int size);
        [DllImport("FsTls.dll")]
        static extern int FsTls_Listen(int port);
        [DllImport("FsTls.dll")]
        public static extern IntPtr FsTls_Accept(out int error);
        [DllImport("FsTls.dll")]
        static extern void FsTls_Stop();
        [DllImport("FsTls.dll")]
        public static extern int FsTls_Read(IntPtr h, byte[] buf, int len);
        [DllImport("FsTls.dll")]
        public static extern int FsTls_Write(IntPtr h, byte[] buf, int len);
        [DllImport("FsTls.dll")]
        public static extern void FsTls_Free(IntPtr h);
        [DllImport("FsTls.dll")]
        static extern int FsTls_ErrorText(int error, byte[] buf, int size);

        /// <summary>
        /// Loads the device key from dir (making it on first run) and returns the
        /// certificate's SHA-256 fingerprint as 64 hex digits.
        /// </summary>
        public static string Init(string dir)
        {
            byte[] fp = new byte[80];
            int r = FsTls_Init(dir, fp, fp.Length);
            if (r != 0) throw new IOException(ErrorText(r));
            return CString(fp);
        }

        const int ListenErrorBase = -40000;

        public static void Listen(int port)
        {
            int r = FsTls_Listen(port);
            if (r != 0) throw new IOException(ErrorText(r));
        }

        public static void Stop()
        {
            try { FsTls_Stop(); } catch { }
        }

        /// <summary>
        /// Waits for the next PC and runs the TLS handshake. Returns null if just that
        /// connection failed (error says why); throws if listening itself failed.
        /// </summary>
        public static TlsStream Accept(out string error)
        {
            int code;
            IntPtr h = FsTls_Accept(out code);
            error = null;
            if (h != IntPtr.Zero) return new TlsStream(h);
            if (code <= ListenErrorBase) throw new IOException(ErrorText(code));
            error = ErrorText(code);
            return null;
        }

        public static string ErrorText(int error)
        {
            byte[] buf = new byte[200];
            try { FsTls_ErrorText(error, buf, buf.Length); }
            catch { }
            string t = CString(buf);
            return t.Length > 0 ? t + " (" + error + ")" : "TLS error " + error;
        }

        static string CString(byte[] b)
        {
            int n = 0;
            while (n < b.Length && b[n] != 0) n++;
            return Encoding.ASCII.GetString(b, 0, n);
        }

        /// <summary>"4F2A-91C7-0B3E-55D1": the first 16 hex digits, as shown on screen.</summary>
        public static string Short(string fingerprint)
        {
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 16 && i < fingerprint.Length; i++)
            {
                if (i > 0 && i % 4 == 0) sb.Append('-');
                sb.Append(fingerprint[i]);
            }
            return sb.ToString();
        }
    }

    /// <summary>A TLS session with one PC. Closing it closes the connection.</summary>
    class TlsStream : Stream
    {
        IntPtr h;
        byte[] inBuf = new byte[16384];   // decrypted bytes not read yet (ReadLine reads one byte at a time)
        int inPos, inLen;
        byte[] outBuf = new byte[0];

        internal TlsStream(IntPtr session)
        {
            h = session;
        }

        public override int Read(byte[] buffer, int offset, int count)
        {
            if (h == IntPtr.Zero) throw new ObjectDisposedException("TlsStream");
            if (count <= 0) return 0;
            if (inPos >= inLen)
            {
                int n = FsTls.FsTls_Read(h, inBuf, inBuf.Length);
                if (n == 0) return 0;                       // the PC closed the connection
                if (n < 0) throw new IOException(FsTls.ErrorText(n));
                inPos = 0; inLen = n;
            }
            int c = Math.Min(count, inLen - inPos);
            Buffer.BlockCopy(inBuf, inPos, buffer, offset, c);
            inPos += c;
            return c;
        }

        public override int ReadByte()
        {
            byte[] one = new byte[1];
            return Read(one, 0, 1) == 1 ? one[0] : -1;
        }

        public override void Write(byte[] buffer, int offset, int count)
        {
            if (h == IntPtr.Zero) throw new ObjectDisposedException("TlsStream");
            if (count <= 0) return;
            byte[] data = buffer;
            if (offset != 0)
            {
                if (outBuf.Length < count) outBuf = new byte[count];
                Buffer.BlockCopy(buffer, offset, outBuf, 0, count);
                data = outBuf;
            }
            int n = FsTls.FsTls_Write(h, data, count);
            if (n != count) throw new IOException(FsTls.ErrorText(n));
        }

        public override void Close()
        {
            if (h != IntPtr.Zero)
            {
                try { FsTls.FsTls_Free(h); } catch { }
                h = IntPtr.Zero;
            }
            base.Close();
        }

        public override bool CanRead { get { return h != IntPtr.Zero; } }
        public override bool CanWrite { get { return h != IntPtr.Zero; } }
        public override bool CanSeek { get { return false; } }
        public override void Flush() { }
        public override long Length { get { throw new NotSupportedException(); } }
        public override long Position
        {
            get { throw new NotSupportedException(); }
            set { throw new NotSupportedException(); }
        }
        public override long Seek(long offset, SeekOrigin origin) { throw new NotSupportedException(); }
        public override void SetLength(long value) { throw new NotSupportedException(); }
    }
}
