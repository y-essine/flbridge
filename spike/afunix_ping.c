/* Wine-leg test for the native plugin's link: connect from a Windows program (Winsock AF_UNIX, the
 * wine-staging ws2_32-af_unix patchset) to a Linux Unix socket in a folder the sandbox shares, and time
 * 2000 64-byte ping round trips. Usage: afunix_ping.exe Z:\path\to\sock */
#include <winsock2.h>
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { ADDRESS_FAMILY sun_family; char sun_path[108]; } SUN;

static int cmp(const void *a, const void *b) { double x = *(double *)a, y = *(double *)b; return x < y ? -1 : x > y; }

int main(int argc, char **argv)
{
    WSADATA w; SOCKET s; SUN a; char buf[64]; static double t[2000]; LARGE_INTEGER f, t0, t1; int i, n;
    setvbuf(stdout, NULL, _IONBF, 0);
    if (argc < 2) { printf("usage: afunix_ping SOCKPATH\n"); return 2; }
    WSAStartup(MAKEWORD(2, 2), &w);
    s = socket(AF_UNIX, SOCK_STREAM, 0);
    if (s == INVALID_SOCKET) { printf("socket(AF_UNIX) failed: %d\n", WSAGetLastError()); return 1; }
    memset(&a, 0, sizeof a); a.sun_family = AF_UNIX; strncpy(a.sun_path, argv[1], sizeof a.sun_path - 1);
    if (connect(s, (struct sockaddr *)&a, sizeof a)) { printf("connect failed: %d\n", WSAGetLastError()); return 1; }
    QueryPerformanceFrequency(&f);
    memset(buf, 'p', sizeof buf);
    for (i = 0; i < 2000; i++) {
        QueryPerformanceCounter(&t0);
        send(s, buf, sizeof buf, 0);
        for (n = 0; n < (int)sizeof buf;) { int r = recv(s, buf + n, sizeof buf - n, 0); if (r <= 0) { printf("recv failed\n"); return 1; } n += r; }
        QueryPerformanceCounter(&t1);
        t[i] = (t1.QuadPart - t0.QuadPart) * 1e3 / f.QuadPart;
    }
    qsort(t, 2000, sizeof t[0], cmp);
    printf("AF_UNIX ok: 2000 round trips, min %.3f p50 %.3f p95 %.3f p99 %.3f max %.3f ms\n", t[0], t[1000], t[1900], t[1980], t[1999]);
    return 0;
}
