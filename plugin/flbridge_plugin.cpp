// flbridge native plugin: does what FL's controller-script API can't, through the plugin SDK's host calls.
//
// Drop it into any mixer slot (Master slot 10 is a good place). The flbridge controller script, running in
// the same FL process, writes a request into <Documents>\Image-Line\FL Studio\Settings\Hardware\flbridge\
// plugin_req.txt, then reads this plugin's parameter 0 as text (plugins.getParamValueString): FL calls GetName
// at once, the plugin runs the request there and writes plugin_res.txt, which the script reads back. (FL gives
// an effect no parameter changes from scripts; a change of parameter 0 still serves, for older scripts.)
//
// Requests (text, one per file), after a first line "id <n>" that the reply's first line repeats (FL's
// Python sandbox can't delete files, so the script tells a fresh reply from a stale one by its id):
//   notes <pattern> <channel> <flags>           then one line per note:
//   <pos> <len> <key> <vel> <pan> <color> <pitch>  (pos/len in PPQ ticks; vel 0..1000 (781 = default);
//                                                  pan -1000..1000; color 0..15; pitch in cents)
//      -> FHD_AddNotesToPR (pattern -1 = current; channel -1 = selected channel; flags 1 = replace notes)
//   load <file>      -> FHD_LoadInChannel: file (e.g. a plugin-database .fst) into the selected channel(s)
//   clip <file>      -> FHD_LoadAudioClip: audio file to the playlist at its selection
//   picker <mode> <category>  -> FHD_ShowPicker
//   projpath         -> FHD_GetProjDataPath: "ok text <path>"
//   midi <port> <status> <data1> <data2> [...]  -> MIDIOut: to the plugins whose MIDI input port is <port>
//                                                  (how FL's MIDI Out drives a VST, program change included)
//   meters           -> "ok text <rms L> <rms R> <peak L> <peak R> <20 bands> <renders> <idles>" (dB x 10)
//   ping
// Result: "ok <host result>" or "err <message>".
//
// It is also an effect: it passes its input through untouched and measures it (peak, RMS, a 20-band spectrum),
// and its window (ui.h) shows those meters and the last ops from activity.log (the daemon appends one line per op).
//
// Built without a C runtime (clang-cl + Wine's headers and import libs + lld-link): see plugin/build.sh.
// The SDK header comes from Image-Line's FL Studio SDK (third_party/flsdk, not in git).

#include <windows.h>
#include <shlobj.h>
#include <string.h>
#include <xmmintrin.h>

#include "fp_plugclass.h"

extern "C" int _fltused = 0;

// ------------------------------------------------------------------ tiny runtime (no CRT)

static HANDLE heap() { return GetProcessHeap(); }
void *operator new(size_t n) { return HeapAlloc(heap(), HEAP_ZERO_MEMORY, n); }
void operator delete(void *p) noexcept { if (p) HeapFree(heap(), 0, p); }
void operator delete(void *p, size_t) noexcept { if (p) HeapFree(heap(), 0, p); }
extern "C" int __cdecl _purecall() { return 0; }
#pragma function(memset)
extern "C" void *__cdecl memset(void *d, int c, size_t n) {
    unsigned char *p = (unsigned char *)d;
    while (n--) *p++ = (unsigned char)c;
    return d;
}
#pragma function(strlen)
extern "C" size_t __cdecl strlen(const char *s) {
    size_t n = 0;
    while (s[n]) n++;
    return n;
}
#pragma function(memcpy)
extern "C" void *__cdecl memcpy(void *d, const void *s, size_t n) {
    unsigned char *p = (unsigned char *)d;
    const unsigned char *q = (const unsigned char *)s;
    while (n--) *p++ = *q++;
    return d;
}

// TFruityPlug's out-of-line members (fp_plugclass.cpp, without its memset include)
void _stdcall TFruityPlug::DestroyObject() { delete this; }
TFruityPlug::TFruityPlug() : HostTag(0), Info(NULL), EditorHandle(0), MonoRender(false) {
    memset(&Reserved, 0, sizeof(Reserved));
}
TFruityPlug::~TFruityPlug() {}

// ------------------------------------------------------------------ text helpers

struct Buf {  // growable byte buffer
    char *p = nullptr;
    size_t n = 0, cap = 0;
    void put(const char *s, size_t len) {
        if (n + len + 1 > cap) {
            size_t c = cap ? cap * 2 : 256;
            while (c < n + len + 1) c *= 2;
            char *q = (char *)HeapAlloc(heap(), 0, c);
            if (p) { memcpy(q, p, n); HeapFree(heap(), 0, p); }
            p = q;
            cap = c;
        }
        memcpy(p + n, s, len);
        n += len;
        p[n] = 0;
    }
    void puts(const char *s) { size_t l = 0; while (s[l]) l++; put(s, l); }
    void puti(long long v) {
        char t[24]; int i = 23; t[i] = 0;
        bool neg = v < 0; unsigned long long u = neg ? -(unsigned long long)v : (unsigned long long)v;
        do { t[--i] = '0' + (char)(u % 10); u /= 10; } while (u);
        if (neg) t[--i] = '-';
        puts(t + i);
    }
    ~Buf() { if (p) HeapFree(heap(), 0, p); }
};

static bool space(char c) { return c == ' ' || c == '\t' || c == '\r'; }

// parse the next integer from *s (skipping spaces); false at end of line / text
static bool next_int(const char **s, long long *out) {
    const char *p = *s;
    while (space(*p)) p++;
    if (*p == '\n' || !*p) { *s = p; return false; }
    bool neg = false;
    if (*p == '-') { neg = true; p++; }
    long long v = 0;
    while (*p >= '0' && *p <= '9') v = v * 10 + (*p++ - '0');
    while (*p && !space(*p) && *p != '\n') p++;  // ignore anything else (e.g. ".5")
    *out = neg ? -v : v;
    *s = p;
    return true;
}

static const char *next_line(const char *p) {
    while (*p && *p != '\n') p++;
    return *p ? p + 1 : p;
}

static bool starts(const char *s, const char *w) {
    while (*w) if (*s++ != *w++) return false;
    return *s == ' ' || *s == '\n' || *s == '\r' || *s == 0;
}

// rest of the line after the command word, trimmed, as a new UTF-8 string
static char *arg_text(const char *line, const char *word) {
    const char *p = line;
    while (*word) { p++; word++; }
    while (space(*p)) p++;
    const char *e = p;
    while (*e && *e != '\n') e++;
    while (e > p && space(e[-1])) e--;
    size_t n = e - p;
    char *out = (char *)HeapAlloc(heap(), 0, n + 1);
    memcpy(out, p, n);
    out[n] = 0;
    return out;
}

// ------------------------------------------------------------------ files

static wchar_t g_dir[MAX_PATH * 2];

static void find_dir() {
    wchar_t docs[MAX_PATH];
    if (SHGetFolderPathW(NULL, CSIDL_PERSONAL, NULL, 0, docs) != S_OK) docs[0] = 0;
    lstrcpyW(g_dir, docs);
    lstrcatW(g_dir, L"\\Image-Line\\FL Studio\\Settings\\Hardware\\flbridge\\");
}

static char *read_file(const wchar_t *name) {
    wchar_t path[MAX_PATH * 2];
    lstrcpyW(path, g_dir);
    lstrcatW(path, name);
    HANDLE f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return nullptr;
    DWORD size = GetFileSize(f, NULL), got = 0;
    char *data = (char *)HeapAlloc(heap(), 0, size + 1);
    if (!ReadFile(f, data, size, &got, NULL)) got = 0;
    data[got] = 0;
    CloseHandle(f);
    return data;
}

static void write_file(const wchar_t *name, const char *data, size_t n) {
    wchar_t path[MAX_PATH * 2], tmp[MAX_PATH * 2];
    lstrcpyW(path, g_dir);
    lstrcatW(path, name);
    lstrcpyW(tmp, path);
    lstrcatW(tmp, L".tmp");
    HANDLE f = CreateFileW(tmp, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return;
    DWORD put;
    WriteFile(f, data, (DWORD)n, &put, NULL);
    CloseHandle(f);
    MoveFileExW(tmp, path, MOVEFILE_REPLACE_EXISTING);
}

// UTF-8 path -> the ANSI string FL's PChar arguments expect (FL is a Delphi app: PChar = AnsiChar here)
static char *to_ansi(const char *utf8) {
    int wn = MultiByteToWideChar(CP_UTF8, 0, utf8, -1, NULL, 0);
    wchar_t *w = (wchar_t *)HeapAlloc(heap(), 0, wn * sizeof(wchar_t));
    MultiByteToWideChar(CP_UTF8, 0, utf8, -1, w, wn);
    int an = WideCharToMultiByte(CP_ACP, 0, w, -1, NULL, 0, NULL, NULL);
    char *a = (char *)HeapAlloc(heap(), 0, an);
    WideCharToMultiByte(CP_ACP, 0, w, -1, a, an, NULL, NULL);
    HeapFree(heap(), 0, w);
    return a;
}

#include "dsp.h"
#include "ui.h"

// ------------------------------------------------------------------ the plugin

static TFruityPlugInfo g_info = {
    CurrentSDKVersion, (char *)"flbridge", (char *)"flbridge", FPF_Type_Effect | FPF_MIDIOut, 1, 0, 0, 0, {0},
};

// FL reads a TNotesParams after FHD_AddNotesToPR has returned (freeing it at once lost notes, seen on 26.1.7):
// keep the last KEEP request buffers alive and free the oldest when a new one comes.
static const int KEEP = 16;

class TBridge : public TFruityPlug {
public:
    TFruityPlugHost *host;
    Meters meters;
    Ui ui;
    int value = 0;
    int served = 0;
    long long last_id = -1;  // the request served last: each is served once, whichever call brings it
    void *keep[KEEP] = {};
    int keep_next = 0;

    void retain(void *p) {
        if (keep[keep_next]) HeapFree(heap(), 0, keep[keep_next]);
        keep[keep_next] = p;
        keep_next = (keep_next + 1) % KEEP;
    }

    ~TBridge() {
        ui.destroy();
        for (int i = 0; i < KEEP; i++)
            if (keep[i]) HeapFree(heap(), 0, keep[i]);
    }

    TBridge(intptr_t tag, TFruityPlugHost *h) : host(h) {
        HostTag = tag;
        Info = &g_info;
        EditorHandle = 0;
        h->Dispatcher(HostTag, FHD_WantIdle, 0, 2);  // 2: always (0 disables it)
        h->Dispatcher(HostTag, FHD_ActivateMIDI, 0, 0);
    }

    intptr_t _stdcall Dispatcher(intptr_t ID, intptr_t Index, intptr_t Value) override {
        if (ID == FPD_ShowEditor) {
            ui.show((HWND)Value, &meters);
            EditorHandle = ui.hwnd;
        } else if (ID == FPD_SetSampleRate && Value > 0) {
            meters.set_rate((float)Value);
        }
        return 0;
    }
    void _stdcall Idle_Public() override {
        meters.tick();
        ui.tick(served);
        if (EditorHandle && !IsWindow(EditorHandle)) EditorHandle = 0;  // never point FL at a dead window
    }
    void _stdcall SaveRestoreState(IStream *Stream, BOOL Save) override {}

    void _stdcall GetName(int Section, int Index, int Value, char *Name) override {
        Name[0] = 0;
        if (Section == FPN_Param && Index == 0) lstrcpyA(Name, "request");
        else if (Section == FPN_ParamValue && Index == 0) {
            // FL asks for this text when the script reads it (plugins.getParamValueString): the request trigger
            // for an effect, which gets no parameter changes from scripts
            serve();
            Buf b; b.puts("served "); b.puti(served);
            lstrcpyA(Name, b.p);
        }
    }

    int _stdcall ProcessEvent(int EventID, int EventValue, int Flags) override { return 0; }

    int _stdcall ProcessParam(int Index, int Value, int RECFlags) override {
        if (Index != 0) return 0;
        if (RECFlags & REC_UpdateValue) {
            if (Value != value) {
                value = Value;
                serve();
            }
        }
        return value;
    }

    void _stdcall Eff_Render(PWAV32FS Src, PWAV32FS Dst, int Length) override {
        if (Dst != Src) memcpy(Dst, Src, sizeof(TWAV32FS) * Length);  // pass through, untouched
        meters.feed((const float *)Src, Length);
    }
    void _stdcall Gen_Render(PWAV32FS Dst, int &Length) override {}
    TVoiceHandle _stdcall TriggerVoice(PVoiceParams VoiceParams, intptr_t SetTag) override { return 0; }
    void _stdcall Voice_Release(TVoiceHandle Handle) override {}
    void _stdcall Voice_Kill(TVoiceHandle Handle) override {}
    int _stdcall Voice_ProcessEvent(TVoiceHandle Handle, int EventID, int EventValue, int Flags) override { return 0; }
    int _stdcall Voice_Render(TVoiceHandle Handle, PWAV32FS DestBuffer, int &Length) override { return 0; }
    void _stdcall NewTick() override {}
    void _stdcall MIDITick() override {}
    void _stdcall MIDIIn(int &Msg) override {}
    void _stdcall MsgIn(intptr_t Msg) override {}
    int _stdcall OutputVoice_ProcessEvent(TOutVoiceHandle Handle, int EventID, int EventValue, int Flags) override { return 0; }
    void _stdcall OutputVoice_Kill(TVoiceHandle Handle) override {}

    void reply(Buf &b) {
        write_file(L"plugin_res.txt", b.p ? b.p : "", b.n);
    }

    void serve() {
        char *req = read_file(L"plugin_req.txt");
        if (!req) return;
        long long id = -1;
        const char *cmd = req;
        if (starts(req, "id")) {
            const char *t = req + 2;
            next_int(&t, &id);
            cmd = next_line(req);
        }
        if (id >= 0 && id == last_id) { HeapFree(heap(), 0, req); return; }  // already answered
        last_id = id;
        served++;
        Buf res;
        if (id >= 0) { res.puts("id "); res.puti(id); res.puts("\n"); }
        serve_cmd(cmd, res);
        HeapFree(heap(), 0, req);
        reply(res);
    }

    void serve_cmd(const char *req, Buf &res) {
        if (starts(req, "ping")) {
            res.puts("ok ");
            res.puti(host->HostVersion);
        } else if (starts(req, "notes")) {
            serve_notes(req, res);
        } else if (starts(req, "load") || starts(req, "clip")) {
            bool clip = starts(req, "clip");
            char *u8 = arg_text(req, "load");
            char *a = to_ansi(u8);
            intptr_t r = host->Dispatcher(HostTag, clip ? FHD_LoadAudioClip : FHD_LoadInChannel, 0, (intptr_t)a);
            res.puts("ok ");
            res.puti(r);
            retain(a);  // same caution for the file name
            HeapFree(heap(), 0, u8);
        } else if (starts(req, "rec start")) {  // the listening recorder (dsp.h): one frame per 100 ms
            meters.rec_start();
            res.puts(meters.rec.on ? "ok 1" : "err no memory for the recorder");
        } else if (starts(req, "rec stop")) {  // writes listen.bin: "FBL1", rate, frame length, count, frames
            int n = meters.rec_stop();
            size_t bytes = 16 + sizeof(float) * FRAME_VALUES * (size_t)n;
            char *buf = (char *)HeapAlloc(heap(), 0, bytes);
            if (!buf) { res.puts("err no memory"); }
            else {
                int head[4] = {0x314C4246, (int)meters.rate, meters.rec.frame_len, n};
                memcpy(buf, head, 16);
                if (n) memcpy(buf + 16, meters.rec.frames, bytes - 16);
                write_file(L"listen.bin", buf, bytes);
                HeapFree(heap(), 0, buf);
                res.puts("ok ");
                res.puti(n);
            }
        } else if (starts(req, "meters")) {
            res.puts("ok text ");
            float v[4] = {meters.rms_db[0], meters.rms_db[1], meters.peak_db[0], meters.peak_db[1]};
            for (int i = 0; i < 4; i++) { res.puti((long long)(v[i] * 10)); res.puts(" "); }
            for (int i = 0; i < BANDS; i++) { res.puti((long long)(meters.band_db[i] * 10)); res.puts(" "); }
            res.puti(meters.renders); res.puts(" "); res.puti(meters.ticks);
        } else if (starts(req, "projpath")) {
            const char *path = (const char *)host->Dispatcher(HostTag, FHD_GetProjDataPath, 0, 0);
            res.puts("ok text ");
            res.puts(path ? path : "");
        } else if (starts(req, "midi")) {
            const char *p = req + 4;
            long long port = 0, st = 0, d1 = 0, d2 = 0;
            int sent = 0;
            next_int(&p, &port);
            while (next_int(&p, &st) && next_int(&p, &d1) && next_int(&p, &d2)) {
                TMIDIOutMsg m = {(unsigned char)st, (unsigned char)d1, (unsigned char)d2, (unsigned char)port};
                intptr_t packed = 0;
                memcpy(&packed, &m, sizeof m);
                host->MIDIOut(HostTag, packed);
                sent++;
            }
            res.puts("ok ");
            res.puti(sent);
        } else if (starts(req, "picker")) {
            const char *p = req + 6;
            long long mode = 0, cat = -1;
            next_int(&p, &mode);
            next_int(&p, &cat);
            res.puts("ok ");
            res.puti(host->Dispatcher(HostTag, FHD_ShowPicker, (intptr_t)mode, (intptr_t)cat));
        } else {
            res.puts("err unknown request");
        }
    }

    void serve_notes(const char *req, Buf &res) {
        const char *p = req + 5;
        long long pat = -1, chan = -1, flags = 0;
        next_int(&p, &pat);
        next_int(&p, &chan);
        next_int(&p, &flags);
        // count note lines
        int count = 0;
        for (const char *q = next_line(p); *q; q = next_line(q)) {
            const char *t = q;
            long long v;
            if (next_int(&t, &v)) count++;
        }
        size_t size = sizeof(TNotesParams) + (count > 0 ? count - 1 : 0) * sizeof(TNoteParams);
        TNotesParams *np = (TNotesParams *)HeapAlloc(heap(), HEAP_ZERO_MEMORY, size);
        np->Target = 1;
        np->Flags = (int)flags;
        np->PatNum = (int)pat;
        np->ChanNum = (int)chan;
        int i = 0;
        for (const char *q = next_line(p); *q && i < count; q = next_line(q)) {
            const char *t = q;
            long long v[7] = {0, 0, 60, 781, 0, 0, 0};
            int k = 0;
            while (k < 7 && next_int(&t, &v[k])) k++;
            if (!k) continue;
            TNoteParams *n = &np->NoteParams[i++];
            n->Position = (int)v[0];
            n->Length = (int)v[1];
            n->Note = (short)v[2];
            // The SDK declares Pan and Vol as int, but FL reads them as floats (Vol 0..1, default 100/128;
            // Pan -1..1): an int there came out as velocity 0. The request gives them in thousandths.
            float vol = (float)v[3] / 1000.0f, pan = (float)v[4] / 1000.0f;
            memcpy(&n->Vol, &vol, sizeof vol);
            memcpy(&n->Pan, &pan, sizeof pan);
            n->Color = (short)v[5];
            n->Pitch = (int)v[6];
        }
        np->Count = i;
        intptr_t r = host->Dispatcher(HostTag, FHD_AddNotesToPR, 0, (intptr_t)np);
        retain(np);
        res.puts("ok ");
        res.puti(r);
        res.puts(" ");
        res.puti(i);
    }
};

extern "C" __declspec(dllexport) TFruityPlug *_stdcall CreatePlugInstance(TFruityPlugHost *Host, intptr_t Tag) {
    if (!g_dir[0]) find_dir();
    return new TBridge(Tag, Host);
}

extern "C" BOOL WINAPI DllMain(HINSTANCE h, DWORD, LPVOID) {
    g_inst = h;
    return TRUE;
}
