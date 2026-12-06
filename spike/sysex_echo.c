/* Wine-leg test without FL: a winmm program that opens "flbridge - to-fl" (input) and
 * "flbridge - from-fl" (output) and sends every flbridge request frame straight back as a response
 * (type byte 1 -> 2). Measures what Wine's winealsa + winmm add on top of the ALSA sequencer.
 * Short messages (the wake CC) are ignored. Lists the MIDI devices Wine sees at start. */
#include <windows.h>
#include <mmsystem.h>
#include <stdio.h>
#include <string.h>

#define NBUF 8
#define BUFSZ 4096
static MIDIHDR hdr[NBUF];
static char mem[NBUF][BUFSZ];
static HANDLE ready;
static volatile LONG queue[64];
static volatile LONG qhead, qtail;

static void CALLBACK on_in(HMIDIIN h, UINT msg, DWORD_PTR inst, DWORD_PTR p1, DWORD_PTR p2)
{
    if (msg == MIM_LONGDATA) {
        MIDIHDR *m = (MIDIHDR *)p1;
        queue[qtail++ & 63] = (LONG)(m - hdr);
        SetEvent(ready);
    }
}

static int find_in(const char *name)
{
    MIDIINCAPSA c; UINT i, n = midiInGetNumDevs();
    for (i = 0; i < n; i++) {
        midiInGetDevCapsA(i, &c, sizeof c);
        printf("  in  %u: %s\n", i, c.szPname);
    }
    for (i = 0; i < n; i++) { midiInGetDevCapsA(i, &c, sizeof c); if (strstr(c.szPname, name)) return i; }
    return -1;
}

static int find_out(const char *name)
{
    MIDIOUTCAPSA c; UINT i, n = midiOutGetNumDevs();
    for (i = 0; i < n; i++) {
        midiOutGetDevCapsA(i, &c, sizeof c);
        printf("  out %u: %s\n", i, c.szPname);
    }
    for (i = 0; i < n; i++) { midiOutGetDevCapsA(i, &c, sizeof c); if (strstr(c.szPname, name)) return i; }
    return -1;
}

int main(void)
{
    HMIDIIN in; HMIDIOUT out; int i, di, dout; MIDIHDR oh; static char obuf[BUFSZ];
    setvbuf(stdout, NULL, _IONBF, 0);
    di = find_in("to-fl"); dout = find_out("from-fl");
    if (di < 0 || dout < 0) { printf("flbridge ports not found (start the hub first)\n"); return 1; }
    ready = CreateEventA(NULL, FALSE, FALSE, NULL);
    if (midiOutOpen(&out, dout, 0, 0, CALLBACK_NULL)) { printf("midiOutOpen failed\n"); return 1; }
    if (midiInOpen(&in, di, (DWORD_PTR)on_in, 0, CALLBACK_FUNCTION)) { printf("midiInOpen failed\n"); return 1; }
    for (i = 0; i < NBUF; i++) {
        hdr[i].lpData = mem[i]; hdr[i].dwBufferLength = BUFSZ;
        midiInPrepareHeader(in, &hdr[i], sizeof hdr[i]);
        midiInAddBuffer(in, &hdr[i], sizeof hdr[i]);
    }
    midiInStart(in);
    printf("echoing (in %d, out %d)\n", di, dout);
    for (;;) {
        WaitForSingleObject(ready, INFINITE);
        while (qhead != qtail) {
            MIDIHDR *m = &hdr[queue[qhead++ & 63]];
            DWORD n = m->dwBytesRecorded;
            if (n >= 7 && (BYTE)m->lpData[0] == 0xF0 && m->lpData[1] == 0x7D && m->lpData[5] == 1) {
                memcpy(obuf, m->lpData, n);
                obuf[5] = 2;
                memset(&oh, 0, sizeof oh);
                oh.lpData = obuf; oh.dwBufferLength = n;
                midiOutPrepareHeader(out, &oh, sizeof oh);
                midiOutLongMsg(out, &oh, sizeof oh);
                while (!(oh.dwFlags & MHDR_DONE)) Sleep(0);
                midiOutUnprepareHeader(out, &oh, sizeof oh);
            }
            midiInAddBuffer(in, m, sizeof *m);
        }
    }
}
