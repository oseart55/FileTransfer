#!/bin/sh
# run.sh - tests FsTls.c on Linux: builds it with the device's wolfSSL settings
# (minus the Windows CE parts), runs a tiny echo server on it, and connects with
# Python's ssl module the way mc55.py does.
#   sh FsTls/test/run.sh /path/to/CeTls/third_party/wolfssl
set -e
HERE=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$HERE/../../CeTls/third_party/wolfssl}
T=$(mktemp -d); cd "$T"
python3 - "$HERE/user_settings.h" > user_settings.h <<'PY'
import sys
s = open(sys.argv[1]).read()
a = s.index('#ifndef _WIN32_WCE'); b = s.index('#endif', a) + 6; s = s[:a] + s[b:]
a = s.index('#define _WINSOCKAPI_'); b = s.index('#undef _WINSOCKAPI_') + 19; s = s[:a] + s[b:]
s = s.replace('#define XVSNPRINTF _vsnprintf', '').replace('#define WOLFSSL_NO_ATOMICS', '')
s += '\nextern int host_seed(unsigned char*, unsigned int);\n#define CUSTOM_RAND_GENERATE_SEED host_seed\n'
print(s)
PY
cat > seed.c <<'C'
#include <sys/random.h>
int host_seed(unsigned char* o, unsigned int n){ while(n){ long r=getrandom(o,n,0); if(r<=0) return -1; o+=r; n-=(unsigned)r; } return 0; }
C
grep -o 'third_party\\wolfssl\\[^"]*\.c' "$HERE/FsTls.vcproj" | sed 's|.*third_party\\wolfssl\\||' | tr '\\' '/' | sort -u > src.txt
for f in $(cat src.txt); do gcc -c -O1 -w -DWOLFSSL_USER_SETTINGS -I. -I"$W" -o "$(basename "$f" .c).o" "$W/$f" & done; wait
cat > server.c <<'C'
#include <stdio.h>
#include <string.h>
#include <wchar.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <unistd.h>
#include <fcntl.h>
#include <stdlib.h>
int FsTls_Init(const wchar_t*, char*, int); void* FsTls_Accept(int, int*);
int FsTls_Read(void*, unsigned char*, int); int FsTls_Write(void*, const unsigned char*, int);
void FsTls_Free(void*); int FsTls_ErrorText(int, char*, int);
int main(int argc, char** argv){
  char fp[80], t[120]; int one=1, conns=argc>2?atoi(argv[2]):2;
  wchar_t dir[256]; mbstowcs(dir, argv[1], 256);
  int r=FsTls_Init(dir, fp, sizeof fp); if(r){ FsTls_ErrorText(r,t,sizeof t); printf("init %d %s\n",r,t); return 1; }
  printf("FP %s\n", fp); fflush(stdout);
  int ls=socket(AF_INET,SOCK_STREAM,0); setsockopt(ls,SOL_SOCKET,SO_REUSEADDR,&one,sizeof one);
  struct sockaddr_in a={0}; a.sin_family=AF_INET; a.sin_port=htons(5051); a.sin_addr.s_addr=htonl(0x7f000001);
  bind(ls,(void*)&a,sizeof a); listen(ls,1); printf("READY\n"); fflush(stdout);
  while(conns--){
    int s=accept(ls,0,0), err;
    if(getenv("NONBLOCK")) fcntl(s,F_SETFL,fcntl(s,F_GETFL)|O_NONBLOCK);  /* as .NET CF may leave it */
    void* h=FsTls_Accept(s,&err);
    if(!h){ FsTls_ErrorText(err,t,sizeof t); printf("accept failed %d %s\n",err,t); fflush(stdout); close(s); continue; }
    unsigned char buf[16384]; int n; long total=0;
    if(argc>3){ /* File Server's line protocol, just enough for mc55.Device: AUTH 1234, PING, QUIT */
      char line[256]; int len=0; unsigned char c;
      while(FsTls_Read(h,&c,1)==1){
        if(c!='\n'){ if(len<255) line[len++]=c; continue; }
        line[len]=0; len=0;
        if(!strcmp(line,"QUIT")) break;
        const char* reply=(!strcmp(line,"AUTH 1234")||!strcmp(line,"PING"))?"OK\n":"ERR wrong PIN\n";
        FsTls_Write(h,(const unsigned char*)reply,(int)strlen(reply));
        printf("line: %s\n", line); fflush(stdout);
      }
      FsTls_Free(h); close(s); continue;
    }
    while((n=FsTls_Read(h,buf,sizeof buf))>0){ total+=n; if(FsTls_Write(h,buf,n)!=n){ printf("write failed\n"); break; } }
    printf("conn done: %ld bytes, last %d\n", total, n); fflush(stdout);
    FsTls_Free(h); close(s);
  }
  return 0; }
C
gcc -O1 -w -DFSTLS_HOST_TEST -DWOLFSSL_USER_SETTINGS -I. -I"$W" -o server server.c "$HERE/FsTls.c" seed.c *.o -lm -lpthread
mkdir -p keydir
NONBLOCK=1 ./server keydir 3 > server.log 2>&1 &  # non-blocking socket: FsTls must wait, not fail
sleep 1
python3 - "$T" <<'PY'
import socket, ssl, hashlib, os, sys, time
T = sys.argv[1]
fp = [l.split()[1] for l in open(T + '/server.log') if l.startswith('FP ')][0]
def conn():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    s = ctx.wrap_socket(socket.create_connection(('127.0.0.1', 5051)))
    return s
s = conn()
der = s.getpeercert(binary_form=True)
got = hashlib.sha256(der).hexdigest().upper()
print('fingerprint matches:', got == fp, fp[:16])
print('version', s.version(), 'cipher', s.cipher()[0])
data = os.urandom(3_000_000)
t = time.time(); s.sendall(data); back = b''
while len(back) < len(data): back += s.recv(65536)
print('echo 3 MB ok:', back == data, '%.2f s' % (time.time() - t))
s.close()
# a plain-TCP (unencrypted) client must not get anywhere
p = socket.create_connection(('127.0.0.1', 5051)); p.sendall(b'AUTH 1234\n'); p.settimeout(3)
try: print('plaintext client got:', p.recv(100)[:20])
except Exception as e: print('plaintext client:', type(e).__name__)
p.close()
time.sleep(0.3)
s = conn(); print('second connection, same key:', hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest().upper() == fp); s.close()
PY
sleep 0.5; cat server.log
ls -la keydir
# a restart must load the saved key, not make a new one
first=$(grep '^FP ' server.log | cut -d' ' -f2)
./server keydir 0 > server2.log 2>&1 || true
second=$(grep '^FP ' server2.log | cut -d' ' -f2)
[ "$first" = "$second" ] && echo "restart keeps the key: yes" || { echo "restart keeps the key: NO ($first vs $second)"; exit 1; }

# mc55.py itself: trust on first use, the PIN only after the key is trusted
./server keydir 6 proto > server3.log 2>&1 &
sleep 1
HOME="$T/home" python3 - "$HERE/.." <<'PY'
import os, sys
os.makedirs(os.environ["HOME"], exist_ok=True)
sys.path.insert(0, sys.argv[1])
import mc55
mc55.PORT = 5051
asked = []
def yes(host, short, full, old): asked.append((short, old)); return True
def no(host, short, full, old): asked.append((short, old)); return False
try: mc55.Device("127.0.0.1", "1234", 5051, confirm=no); print("refused key: CONNECTED (bad)")
except mc55.KeyRejected as e: print("refused key -> not connected:", e)
d = mc55.Device("127.0.0.1", "1234", 5051, confirm=yes); d.ping(); d.close(); print("first use, confirmed -> ping ok")
d = mc55.Device("127.0.0.1", "1234", 5051, confirm=no); d.close(); print("known key -> connects without asking:", len(asked) == 2)
# pretend this address used to have another key
import json
k = json.load(open(mc55.KNOWN_DEVICES)); fp = k["hosts"]["127.0.0.1"]
k = {"keys": {"AB" * 32: {"host": "127.0.0.1"}}, "hosts": {"127.0.0.1": "AB" * 32}}; json.dump(k, open(mc55.KNOWN_DEVICES, "w"))
try: mc55.Device("127.0.0.1", "1234", 5051, confirm=no); print("changed key: CONNECTED (bad)")
except mc55.KeyRejected as e: print("changed key -> refused, warning had old key:", asked[-1][1] == "ABAB-ABAB-ABAB-ABAB")
print("forget:", mc55.forget_device("127.0.0.1"))
d = mc55.Device("127.0.0.1", "1234", 5051, confirm=yes); d.close(); print("after forget, confirmed again -> ok")
try: mc55.Device("127.0.0.1", "9999", 5051, confirm=yes); print("wrong PIN accepted (bad)")
except RuntimeError as e: print("wrong PIN ->", e)
PY
sleep 0.5; echo "server saw:"; grep '^line' server3.log
