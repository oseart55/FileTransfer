/* FsTls.c - TLS 1.3 for File Server (FileServer.exe), backed by wolfSSL.
 *
 * File Server accepts a TCP connection, hands the socket to FsTls_Accept, and
 * from then on reads and writes through FsTls_Read / FsTls_Write, so every
 * byte (the PIN included) is encrypted.
 *
 * The device proves who it is with its own key: an ECDSA P-256 key and a
 * self-signed certificate made on first run and kept next to the exe
 * (fileserver.key / fileserver.crt). File Server shows the certificate's
 * fingerprint on screen; the PC client compares it the first time it meets
 * the device and remembers it after that.
 *
 *   int   FsTls_Init(dir, fingerprint, size)   load or make the key; 0 = ok
 *   void* FsTls_Accept(socket, &error)         TLS handshake on an accepted socket
 *   int   FsTls_Read(h, buf, len)              >0 bytes, 0 closed, <0 error
 *   int   FsTls_Write(h, buf, len)             len, or <0 error
 *   void  FsTls_Free(h)                        close_notify and free (not the socket)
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
#include <stdio.h>

#ifdef FSTLS_HOST_TEST
  #include <wchar.h>
  #include <stdlib.h>
  #define FSTLS_API
#else
  #include <windows.h>
  #define FSTLS_API   /* exported by FsTls.def */
#endif

#define FSTLS_E_KEY      -1001   /* couldn't make or read the device key */
#define FSTLS_E_SETUP    -1002   /* wolfSSL setup failed                 */
#define FSTLS_E_NOINIT   -1003   /* FsTls_Init wasn't called / failed    */

static WOLFSSL_CTX* g_ctx;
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

    g_ctx = wolfSSL_CTX_new(wolfTLSv1_3_server_method());
    if (!g_ctx) return FSTLS_E_SETUP;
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

FSTLS_API void* FsTls_Accept(int sock, int* error)
{
    WOLFSSL* ssl;
    int ret;
    if (error) *error = 0;
    if (!g_ctx) { if (error) *error = FSTLS_E_NOINIT; return NULL; }
    ssl = wolfSSL_new(g_ctx);
    if (!ssl) { if (error) *error = FSTLS_E_SETUP; return NULL; }
    wolfSSL_set_fd(ssl, sock);
    ret = wolfSSL_accept(ssl);
    if (ret != WOLFSSL_SUCCESS) {
        if (error) *error = wolfSSL_get_error(ssl, ret);
        wolfSSL_free(ssl);
        return NULL;
    }
    return ssl;
}

FSTLS_API int FsTls_Read(void* h, unsigned char* buf, int len)
{
    WOLFSSL* ssl = (WOLFSSL*)h;
    int n, err;
    if (!ssl) return FSTLS_E_NOINIT;
    n = wolfSSL_read(ssl, buf, len);
    if (n > 0) return n;
    err = wolfSSL_get_error(ssl, n);
    if (err == WOLFSSL_ERROR_ZERO_RETURN || n == 0) return 0;     /* the PC closed */
    return err < 0 ? err : -1;
}

FSTLS_API int FsTls_Write(void* h, const unsigned char* buf, int len)
{
    WOLFSSL* ssl = (WOLFSSL*)h;
    int n;
    if (!ssl) return FSTLS_E_NOINIT;
    n = wolfSSL_write(ssl, buf, len);
    if (n == len) return n;
    n = wolfSSL_get_error(ssl, n);
    return n < 0 ? n : -1;
}

FSTLS_API void FsTls_Free(void* h)
{
    WOLFSSL* ssl = (WOLFSSL*)h;
    if (!ssl) return;
    wolfSSL_shutdown(ssl);
    wolfSSL_free(ssl);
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
        wolfSSL_ERR_error_string_n((unsigned long)error, buf, (unsigned long)size);
        return (int)strlen(buf);
    }
    strncpy(buf, t, size - 1);
    buf[size - 1] = 0;
    return (int)strlen(buf);
}
