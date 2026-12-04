/* FsTls.c - TLS 1.3 for File Server (FileServer.exe), backed by wolfSSL.
 *
 * FsTls owns File Server's network side: it listens on the port, accepts each
 * PC with its own Winsock sockets (the .NET Compact Framework's Socket.Handle
 * isn't a Winsock socket, so .NET sockets can't be handed over), runs the TLS
 * handshake, and from then on File Server reads and writes through
 * FsTls_Read / FsTls_Write, so every byte (the PIN included) is encrypted.
 *
 * The device proves who it is with its own key: an ECDSA P-256 key and a
 * self-signed certificate made on first run and kept next to the exe
 * (fileserver.key / fileserver.crt). File Server shows the certificate's
 * fingerprint on screen; the PC client compares it the first time it meets
 * the device and remembers it after that.
 *
 *   int   FsTls_Init(dir, fingerprint, size)   load or make the key; 0 = ok
 *   int   FsTls_Listen(port)                   start listening; 0 = ok
 *   void* FsTls_Accept(&error)                 wait for a PC, TLS handshake; NULL = failed
 *   void  FsTls_Stop()                         stop listening (wakes a waiting Accept)
 *   int   FsTls_Read(h, buf, len)              >0 bytes, 0 closed, <0 error
 *   int   FsTls_Write(h, buf, len)             len, or <0 error
 *   void  FsTls_Free(h)                        close_notify, close the socket, free
 *   int   FsTls_ErrorText(error, buf, size)    readable text for an error code
 */
#include <wolfssl/wolfcrypt/settings.h>
#include <wolfssl/ssl.h>
#include <wolfssl/error-ssl.h>
#include <wolfssl/wolfcrypt/asn_public.h>
#include <wolfssl/wolfcrypt/ecc.h>
#include <wolfssl/wolfcrypt/random.h>
#include <wolfssl/wolfcrypt/sha256.h>
#include <wolfssl/wolfcrypt/error-crypt.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>

#ifdef FSTLS_HOST_TEST
  #include <wchar.h>
  #include <stdlib.h>
  #include <errno.h>
  #include <sys/socket.h>
  #include <sys/select.h>
  #include <netinet/in.h>
  #include <unistd.h>
  #define closesocket close
  #define INVALID_SOCKET (-1)
  #define FSTLS_API
  typedef int SOCKET;
  #define SOCK_LAST_ERROR()  errno
  #define SOCK_WOULDBLOCK(e) ((e) == EWOULDBLOCK || (e) == EAGAIN)
  #define SOCK_INTR(e)       ((e) == EINTR)
#else
  #include <winsock2.h>
  #include <windows.h>
  #define FSTLS_API   /* exported by FsTls.def */
  #define SOCK_LAST_ERROR()  WSAGetLastError()
  #define SOCK_WOULDBLOCK(e) ((e) == WSAEWOULDBLOCK)
  #define SOCK_INTR(e)       ((e) == WSAEINTR)
#endif

#define FSTLS_E_KEY      -1001   /* couldn't make or read the device key */
#define FSTLS_E_SETUP    -1002   /* wolfSSL setup failed                 */
#define FSTLS_E_NOINIT   -1003   /* FsTls_Init wasn't called / failed    */
#define FSTLS_E_SOCKET   -20000  /* -20000 - n: socket error n (WSAGetLastError) */
#define FSTLS_E_LISTEN   -40000  /* -40000 - n: listening failed with socket error n */

#define IO_WAIT_SECONDS  300     /* give up on a silent PC after 5 minutes, like File Server */

static WOLFSSL_CTX* g_ctx;
static volatile SOCKET g_listen = INVALID_SOCKET;
static unsigned char g_cert[1024], g_key[256];
static int g_certLen, g_keyLen;

/* ------------------------------------------------------------- files */

static int read_file(const wchar_t* path, unsigned char* buf, int size)
{
#ifdef FSTLS_HOST_TEST
    char p[512]; FILE* f; int n;
    wcstombs(p, path, sizeof(p));
    f = fopen(p, "rb");
    if (!f) return -1;
    n = (int)fread(buf, 1, size, f);
    fclose(f);
    return n;
#else
    DWORD n = 0;
    HANDLE h = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) return -1;
    if (!ReadFile(h, buf, size, &n, NULL)) n = 0;
    CloseHandle(h);
    return (int)n;
#endif
}

static int write_file(const wchar_t* path, const unsigned char* buf, int len)
{
#ifdef FSTLS_HOST_TEST
    char p[512]; FILE* f; int ok;
    wcstombs(p, path, sizeof(p));
    f = fopen(p, "wb");
    if (!f) return -1;
    ok = fwrite(buf, 1, len, f) == (size_t)len;
    fclose(f);
    return ok ? 0 : -1;
#else
    DWORD n = 0;
    BOOL ok;
    HANDLE h = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) return -1;
    ok = WriteFile(h, buf, len, &n, NULL) && n == (DWORD)len;
    CloseHandle(h);
    return ok ? 0 : -1;
#endif
}

static void join(wchar_t* out, int size, const wchar_t* dir, const wchar_t* name)
{
    int n = (int)wcslen(dir);
    if (n > size - 40) n = size - 40;
    memcpy(out, dir, n * sizeof(wchar_t));
    if (n > 0 && out[n - 1] != L'\\' && out[n - 1] != L'/') out[n++] = L'\\';
#ifdef FSTLS_HOST_TEST
    out[n - 1] = L'/';
#endif
    wcscpy(out + n, name);
}

/* ------------------------------------------------------- device key */

/* Make a P-256 key and a self-signed certificate for it. */
static int make_key(void)
{
    WC_RNG rng;
    ecc_key key;
    Cert cert;
    int ret;

    if (wc_InitRng(&rng) != 0) return -1;
    ret = wc_ecc_init(&key);
    if (ret == 0) ret = wc_ecc_make_key(&rng, 32, &key);
    if (ret == 0) ret = wc_InitCert(&cert);
    if (ret == 0) {
        strncpy(cert.subject.commonName, "MC55 File Server", CTC_NAME_SIZE);
        strncpy(cert.subject.org, "File Server device key", CTC_NAME_SIZE);
        cert.isCA = 0;
        cert.sigType = CTC_SHA256wECDSA;
        cert.daysValid = 36500;          /* the PC checks the fingerprint, not dates */
        ret = wc_MakeCert_ex(&cert, g_cert, sizeof(g_cert), ECC_TYPE, &key, &rng);
    }
    if (ret >= 0) ret = wc_SignCert_ex(cert.bodySz, cert.sigType, g_cert, sizeof(g_cert), ECC_TYPE, &key, &rng);
    if (ret > 0) {
        g_certLen = ret;
        ret = wc_EccKeyToDer(&key, g_key, sizeof(g_key));
        if (ret > 0) { g_keyLen = ret; ret = 0; }
    }
    wc_ecc_free(&key);
    wc_FreeRng(&rng);
    return ret == 0 ? 0 : -1;
}

static int io_recv(WOLFSSL* ssl, char* buf, int sz, void* ctx);
static int io_send(WOLFSSL* ssl, char* buf, int sz, void* ctx);

FSTLS_API int FsTls_Init(const wchar_t* dir, char* fingerprint, int size)
{
    wchar_t keyPath[300], certPath[300];
    unsigned char hash[WC_SHA256_DIGEST_SIZE];
    int i, n;

    if (g_ctx) wolfSSL_CTX_free(g_ctx);
    g_ctx = NULL;
    wolfSSL_Init();

    join(keyPath, 300, dir, L"fileserver.key");
    join(certPath, 300, dir, L"fileserver.crt");
    g_keyLen = read_file(keyPath, g_key, sizeof(g_key));
    g_certLen = read_file(certPath, g_cert, sizeof(g_cert));
    if (g_keyLen <= 0 || g_certLen <= 0) {
        if (make_key() != 0) return FSTLS_E_KEY;
        if (write_file(keyPath, g_key, g_keyLen) != 0 || write_file(certPath, g_cert, g_certLen) != 0)
            return FSTLS_E_KEY;
    }

#ifndef FSTLS_HOST_TEST
    {
        /* File Server's sockets come from .NET; start Winsock for this DLL too
           (counted per caller, so this never disturbs .NET's own use). */
        WSADATA wsa;
        WSAStartup(MAKEWORD(2, 2), &wsa);
    }
#endif
    g_ctx = wolfSSL_CTX_new(wolfTLSv1_3_server_method());
    if (!g_ctx) return FSTLS_E_SETUP;
    wolfSSL_CTX_SetIORecv(g_ctx, io_recv);
    wolfSSL_CTX_SetIOSend(g_ctx, io_send);
    if (wolfSSL_CTX_use_certificate_buffer(g_ctx, g_cert, g_certLen, WOLFSSL_FILETYPE_ASN1) != WOLFSSL_SUCCESS ||
        wolfSSL_CTX_use_PrivateKey_buffer(g_ctx, g_key, g_keyLen, WOLFSSL_FILETYPE_ASN1) != WOLFSSL_SUCCESS) {
        wolfSSL_CTX_free(g_ctx);
        g_ctx = NULL;
        return FSTLS_E_KEY;
    }
    /* ChaCha20 first: much faster than AES on this CPU. */
    wolfSSL_CTX_set_cipher_list(g_ctx, "TLS13-CHACHA20-POLY1305-SHA256:TLS13-AES128-GCM-SHA256:TLS13-AES256-GCM-SHA384");

    /* Fingerprint: SHA-256 of the certificate. The full 64 hex digits go back to
       the caller; File Server shows the first 16 in groups of four. */
    if (wc_Sha256Hash(g_cert, g_certLen, hash) != 0) return FSTLS_E_KEY;
    if (fingerprint && size > 0) {
        n = 0;
        for (i = 0; i < WC_SHA256_DIGEST_SIZE && n + 2 < size; i++)
            n += sprintf(fingerprint + n, "%02X", hash[i]);
        fingerprint[n] = 0;
    }
    return 0;
}

/* ---------------------------------------------------------- sessions */

/* FsTls does its own socket I/O instead of wolfSSL's built-in one: it keeps
   the real socket error (so a failure says *why*), and copes with a socket
   the .NET Compact Framework left in non-blocking mode by waiting in select(). */
typedef struct {
    WOLFSSL* ssl;
    SOCKET   sock;
    int      sockErr;   /* last socket error, 0 if none */
} Session;

/* Waits until the socket can be read (or written); 0 = ready. */
static int wait_socket(Session* s, int forWrite)
{
    fd_set set;
    struct timeval tv;
    int r;
    FD_ZERO(&set);
    FD_SET(s->sock, &set);
    tv.tv_sec = IO_WAIT_SECONDS;
    tv.tv_usec = 0;
    r = select((int)s->sock + 1, forWrite ? NULL : &set, forWrite ? &set : NULL, NULL, &tv);
    if (r > 0) return 0;
#ifdef FSTLS_HOST_TEST
    s->sockErr = r == 0 ? ETIMEDOUT : SOCK_LAST_ERROR();
#else
    s->sockErr = r == 0 ? WSAETIMEDOUT : SOCK_LAST_ERROR();
#endif
    return -1;
}

static int io_recv(WOLFSSL* ssl, char* buf, int sz, void* ctx)
{
    Session* s = (Session*)ctx;
    int n, e;
    (void)ssl;
    for (;;) {
        n = recv(s->sock, buf, sz, 0);
        if (n > 0) return n;
        if (n == 0) return WOLFSSL_CBIO_ERR_CONN_CLOSE;
        e = SOCK_LAST_ERROR();
        if (SOCK_INTR(e)) continue;
        if (SOCK_WOULDBLOCK(e)) {
            if (wait_socket(s, 0) == 0) continue;
            return WOLFSSL_CBIO_ERR_GENERAL;
        }
        s->sockErr = e;
        return WOLFSSL_CBIO_ERR_GENERAL;
    }
}

static int io_send(WOLFSSL* ssl, char* buf, int sz, void* ctx)
{
    Session* s = (Session*)ctx;
    int n, e;
    (void)ssl;
    for (;;) {
        n = send(s->sock, buf, sz, 0);
        if (n >= 0) return n;
        e = SOCK_LAST_ERROR();
        if (SOCK_INTR(e)) continue;
        if (SOCK_WOULDBLOCK(e)) {
            if (wait_socket(s, 1) == 0) continue;
            return WOLFSSL_CBIO_ERR_GENERAL;
        }
        s->sockErr = e;
        return WOLFSSL_CBIO_ERR_GENERAL;
    }
}

/* wolfSSL's error, or the socket error behind it. */
static int session_error(Session* s, int ret)
{
    int err = wolfSSL_get_error(s->ssl, ret);
    if (s->sockErr) return FSTLS_E_SOCKET - s->sockErr;
    return err < 0 ? err : -1;
}

FSTLS_API int FsTls_Listen(int port)
{
    struct sockaddr_in a;
    int one = 1;
    SOCKET s;
    if (g_listen != INVALID_SOCKET) return 0;
    s = socket(AF_INET, SOCK_STREAM, 0);
    if (s == INVALID_SOCKET) return FSTLS_E_LISTEN - SOCK_LAST_ERROR();
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, (const char*)&one, sizeof(one));
    memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET;
    a.sin_port = htons((unsigned short)port);
    a.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(s, (struct sockaddr*)&a, sizeof(a)) != 0 || listen(s, 2) != 0) {
        int e = SOCK_LAST_ERROR();
        closesocket(s);
        return FSTLS_E_LISTEN - e;
    }
    g_listen = s;
    return 0;
}

FSTLS_API void FsTls_Stop(void)
{
    SOCKET s = g_listen;
    g_listen = INVALID_SOCKET;
    if (s != INVALID_SOCKET) closesocket(s);
}

static void set_timeout(SOCKET s, int option, int ms)
{
#ifdef FSTLS_HOST_TEST
    struct timeval tv;
    tv.tv_sec = ms / 1000;
    tv.tv_usec = (ms % 1000) * 1000;
    setsockopt(s, SOL_SOCKET, option, (const char*)&tv, sizeof(tv));
#else
    setsockopt(s, SOL_SOCKET, option, (const char*)&ms, sizeof(ms));
#endif
}

/* Waits for the next PC and runs the TLS handshake. On failure *error says why:
   <= FSTLS_E_LISTEN means listening itself failed (or FsTls_Stop was called);
   anything else was just that one connection. */
FSTLS_API void* FsTls_Accept(int* error)
{
    Session* s;
    SOCKET c, l = g_listen;
    int ret;
    if (error) *error = 0;
    if (!g_ctx) { if (error) *error = FSTLS_E_NOINIT; return NULL; }
    if (l == INVALID_SOCKET) { if (error) *error = FSTLS_E_LISTEN; return NULL; }
    c = accept(l, NULL, NULL);
    if (c == INVALID_SOCKET) { if (error) *error = FSTLS_E_LISTEN - SOCK_LAST_ERROR(); return NULL; }

    /* Drop a PC that goes silent for 5 minutes (e.g. it lost Wi-Fi) or stops
       reading for a minute, or this one-client-at-a-time server would hang. */
    set_timeout(c, SO_RCVTIMEO, 300000);
    set_timeout(c, SO_SNDTIMEO, 60000);

    s = (Session*)calloc(1, sizeof(Session));
    if (!s) { closesocket(c); if (error) *error = FSTLS_E_SETUP; return NULL; }
    s->sock = c;
    s->ssl = wolfSSL_new(g_ctx);
    if (!s->ssl) { closesocket(c); free(s); if (error) *error = FSTLS_E_SETUP; return NULL; }
    wolfSSL_SetIOReadCtx(s->ssl, s);
    wolfSSL_SetIOWriteCtx(s->ssl, s);
    ret = wolfSSL_accept(s->ssl);
    if (ret != WOLFSSL_SUCCESS) {
        if (error) *error = session_error(s, ret);
        wolfSSL_free(s->ssl);
        closesocket(c);
        free(s);
        return NULL;
    }
    return s;
}

FSTLS_API int FsTls_Read(void* h, unsigned char* buf, int len)
{
    Session* s = (Session*)h;
    int n, err;
    if (!s) return FSTLS_E_NOINIT;
    n = wolfSSL_read(s->ssl, buf, len);
    if (n > 0) return n;
    err = wolfSSL_get_error(s->ssl, n);
    if (err == WOLFSSL_ERROR_ZERO_RETURN) return 0;            /* close_notify from the PC */
    if (!s->sockErr && (n == 0 || err == SOCKET_PEER_CLOSED_E)) return 0;  /* the PC just closed */
    return session_error(s, n);
}

FSTLS_API int FsTls_Write(void* h, const unsigned char* buf, int len)
{
    Session* s = (Session*)h;
    int n;
    if (!s) return FSTLS_E_NOINIT;
    n = wolfSSL_write(s->ssl, buf, len);
    if (n == len) return n;
    return session_error(s, n);
}

FSTLS_API void FsTls_Free(void* h)
{
    Session* s = (Session*)h;
    if (!s) return;
    if (!s->sockErr) wolfSSL_shutdown(s->ssl);
    wolfSSL_free(s->ssl);
    closesocket(s->sock);
    free(s);
}

static const char* socket_error_name(int e)
{
#ifdef FSTLS_HOST_TEST
    (void)e;
    return "";
#else
    switch (e) {
    case WSANOTINITIALISED: return "Winsock not started";
    case WSAENOTSOCK:       return "not a socket";
    case WSAECONNRESET:     return "connection reset by the PC";
    case WSAECONNABORTED:   return "connection aborted";
    case WSAETIMEDOUT:      return "timed out";
    case WSAESHUTDOWN:      return "socket shut down";
    case WSAENOTCONN:       return "not connected";
    case WSAENETDOWN:       return "network down";
    case WSAEINVAL:         return "invalid argument";
    case WSAEADDRINUSE:     return "port in use (is File Server already running?)";
    case WSAEINTR:          return "interrupted";
    default:                return "";
    }
#endif
}

FSTLS_API int FsTls_ErrorText(int error, char* buf, int size)
{
    const char* t;
    if (!buf || size <= 0) return 0;
    switch (error) {
    case FSTLS_E_KEY:    t = "couldn't make or read the device key (fileserver.key / .crt)"; break;
    case FSTLS_E_SETUP:  t = "TLS setup failed"; break;
    case FSTLS_E_NOINIT: t = "TLS isn't set up"; break;
    default:
        if (error <= FSTLS_E_LISTEN) {
            int e = FSTLS_E_LISTEN - error;
            const char* name = socket_error_name(e);
            if (e == 0) sprintf(buf, "not listening");
            else sprintf(buf, size > 80 ? "listening failed, socket error %d%s%s" : "socket error %d", e, *name ? ": " : "", name);
            return (int)strlen(buf);
        }
        if (error <= FSTLS_E_SOCKET) {
            int e = FSTLS_E_SOCKET - error;
            const char* name = socket_error_name(e);
            sprintf(buf, size > 80 ? "socket error %d%s%s" : "socket error %d", e, *name ? ": " : "", name);
            return (int)strlen(buf);
        }
        wolfSSL_ERR_error_string_n((unsigned long)error, buf, (unsigned long)size);
        return (int)strlen(buf);
    }
    strncpy(buf, t, size - 1);
    buf[size - 1] = 0;
    return (int)strlen(buf);
}
