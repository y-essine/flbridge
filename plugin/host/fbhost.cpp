// fbhost: a headless stand-in for FL Studio, to test flbridge_x64.dll without FL (run under Wine; see
// plugin/host/run.sh and `flbridge plugin test`).
//
//   fbhost.exe DLL OUTDIR [rate] [seconds] [sine Hz] [sine dB]
//
// It loads the plugin like FL does (CreatePlugInstance with a host object), sets the sample rate, then in real
// time (the meters run on the wall clock) feeds it a stereo test signal in 512-sample buffers and calls its idle
// hook every 20 ms. It checks that the audio passes through bit for bit, asks the plugin for its meters through
// the same request files the FL script uses, opens and closes its editor several times (FL destroys its plugin
// window on close, so the parent is destroyed each time), and captures the editor to OUTDIR/ui.bmp with
// WM_PRINTCLIENT, never showing a window. Results go to stdout, one "key value" per line; the exit code is the
// number of failed checks.
//
// No C runtime, like the plugin (clang-cl /Zl): the few helpers it needs are below.

#include <windows.h>
#include <shellapi.h>
#include <shlobj.h>
#include <xmmintrin.h>
#include "fp_plugclass.h"
#include "../dsp.h"

extern "C" int _fltused = 0;
static HANDLE heap() { return GetProcessHeap(); }
void *operator new(size_t n) { return HeapAlloc(heap(), HEAP_ZERO_MEMORY, n); }
void operator delete(void *p) noexcept { if (p) HeapFree(heap(), 0, p); }
void operator delete(void *p, size_t) noexcept { if (p) HeapFree(heap(), 0, p); }
extern "C" int __cdecl _purecall() { return 0; }
extern "C" void *__cdecl memset(void *d, int c, size_t n) {
    unsigned char *p = (unsigned char *)d;
    while (n--) *p++ = (unsigned char)c;
    return d;
}
extern "C" void *__cdecl memcpy(void *d, const void *s, size_t n) {
    unsigned char *a = (unsigned char *)d; const unsigned char *b = (const unsigned char *)s;
    while (n--) *a++ = *b++;
    return d;
}

// ------------------------------------------------------------------ output

static void out(const char *s) {
    DWORD n;
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), s, lstrlenA(s), &n, NULL);
}
static void out_int(long long v) {
    char t[24]; int i = 23; t[i] = 0;
    bool neg = v < 0; unsigned long long u = neg ? -(unsigned long long)v : (unsigned long long)v;
    do { t[--i] = '0' + (char)(u % 10); u /= 10; } while (u);
    if (neg) t[--i] = '-';
    out(t + i);
}
static void kv(const char *k, long long v) { out(k); out(" "); out_int(v); out("\n"); }
static void kvs(const char *k, const char *v) { out(k); out(" "); out(v); out("\n"); }
static int failures = 0;
static void check(const char *what, bool ok) {
    out(ok ? "pass " : "FAIL "); out(what); out("\n");
    if (!ok) failures++;
}

static double parse_num(const wchar_t *s) {  // "48000", "-12.5"
    double v = 0, scale = 0; bool neg = false;
    if (*s == '-') { neg = true; s++; }
    for (; *s; s++) {
        if (*s == '.') { scale = 1; continue; }
        if (*s < '0' || *s > '9') break;
        v = v * 10 + (*s - '0');
        if (scale) scale *= 10;
    }
    if (scale) v /= scale;
    return neg ? -v : v;
}

// ------------------------------------------------------------------ the host

class Host : public TFruityPlugHost {
public:
    int idle_mode = -1, dispatches = 0;
    Host() { HostVersion = 26001007; }
    intptr_t _stdcall Dispatcher(TPluginTag, intptr_t ID, intptr_t, intptr_t Value) override {
        dispatches++;
        if (ID == FHD_WantIdle) idle_mode = (int)Value;
        return 0;
    }
#include "host_stubs.h"  // every other method: does nothing, returns 0 (generated from the SDK by build.sh)
};

// ------------------------------------------------------------------ the request files (as the FL script uses them)

static wchar_t g_dir[MAX_PATH * 2];

static void make_dirs() {  // Documents\Image-Line\FL Studio\Settings\Hardware\flbridge\, as the plugin computes it
    wchar_t docs[MAX_PATH];
    if (SHGetFolderPathW(NULL, CSIDL_PERSONAL, NULL, 0, docs) != S_OK) return;
    const wchar_t *parts[] = {L"\\Image-Line", L"\\FL Studio", L"\\Settings", L"\\Hardware", L"\\flbridge"};
    lstrcpyW(g_dir, docs);
    for (const wchar_t *p : parts) { lstrcatW(g_dir, p); CreateDirectoryW(g_dir, NULL); }
    lstrcatW(g_dir, L"\\");
}

static bool write_text(const wchar_t *name, const char *text) {
    wchar_t path[MAX_PATH * 2];
    lstrcpyW(path, g_dir); lstrcatW(path, name);
    HANDLE f = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return false;
    DWORD n;
    WriteFile(f, text, lstrlenA(text), &n, NULL);
    CloseHandle(f);
    return true;
}

static char *read_text(const wchar_t *name) {
    wchar_t path[MAX_PATH * 2];
    lstrcpyW(path, g_dir); lstrcatW(path, name);
    HANDLE f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return nullptr;
    DWORD size = GetFileSize(f, NULL), got = 0;
    char *buf = (char *)HeapAlloc(heap(), HEAP_ZERO_MEMORY, size + 1);
    ReadFile(f, buf, size, &got, NULL);
    CloseHandle(f);
    return buf;
}

static int next_id = 1000;

// a request, served the way the FL script triggers it (reading the parameter's text -> GetName); the reply's
// text after the "id N" line, or null
static char *ask(TFruityPlug *plug, const char *req) {
    char head[64] = "id ", line[512];
    int id = ++next_id, n = 3;
    char t[16]; int i = 15; t[i] = 0;
    do { t[--i] = '0' + id % 10; id /= 10; } while (id);
    lstrcpyA(head + n, t + i);
    lstrcpyA(line, head); lstrcatA(line, "\n"); lstrcatA(line, req);
    if (!write_text(L"plugin_req.txt", line)) return nullptr;
    char name[256] = {};
    plug->GetName(FPN_ParamValue, 0, 0, name);
    char *res = read_text(L"plugin_res.txt");
    if (!res) return nullptr;
    int hl = lstrlenA(head);
    for (int k = 0; k < hl; k++) if (res[k] != head[k]) return nullptr;
    char *body = res + hl;
    while (*body == '\r' || *body == '\n') body++;
    return body;
}

// ------------------------------------------------------------------ the editor

static LRESULT CALLBACK parent_proc(HWND h, UINT m, WPARAM w, LPARAM l) { return DefWindowProcW(h, m, w, l); }

static HWND make_parent() {  // like FL's plugin form: a window that is never shown here
    static bool reg = false;
    if (!reg) {
        WNDCLASSW wc = {};
        wc.lpfnWndProc = parent_proc;
        wc.hInstance = GetModuleHandleW(NULL);
        wc.lpszClassName = L"fbhost_form";
        RegisterClassW(&wc);
        reg = true;
    }
    return CreateWindowExW(0, L"fbhost_form", L"fbhost", WS_OVERLAPPEDWINDOW, 0, 0, 800, 600, NULL, NULL,
                           GetModuleHandleW(NULL), NULL);
}

static bool capture(HWND w, const wchar_t *path) {  // the editor's pixels, via WM_PRINTCLIENT, to a 32-bit BMP
    RECT r;
    if (!GetClientRect(w, &r)) return false;
    int W = r.right, H = r.bottom;
    if (W <= 0 || H <= 0) return false;
    BITMAPINFO bi = {};
    bi.bmiHeader.biSize = sizeof bi.bmiHeader;
    bi.bmiHeader.biWidth = W; bi.bmiHeader.biHeight = -H;
    bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = BI_RGB;
    void *bits = nullptr;
    HDC dc = CreateCompatibleDC(NULL);
    HBITMAP bmp = CreateDIBSection(dc, &bi, DIB_RGB_COLORS, &bits, NULL, 0);
    HGDIOBJ old = SelectObject(dc, bmp);
    memset(bits, 0, (size_t)W * H * 4);
    SendMessageW(w, WM_PRINTCLIENT, (WPARAM)dc, PRF_CLIENT);
    GdiFlush();
    BITMAPFILEHEADER fh = {};
    DWORD img = (DWORD)W * H * 4;
    fh.bfType = 0x4D42; fh.bfOffBits = sizeof fh + sizeof bi.bmiHeader; fh.bfSize = fh.bfOffBits + img;
    bool ok = false;
    HANDLE f = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (f != INVALID_HANDLE_VALUE) {
        DWORD n;
        WriteFile(f, &fh, sizeof fh, &n, NULL);
        WriteFile(f, &bi.bmiHeader, sizeof bi.bmiHeader, &n, NULL);
        WriteFile(f, bits, img, &n, NULL);
        CloseHandle(f);
        ok = true;
    }
    // something was drawn: not all one color
    unsigned *px = (unsigned *)bits, first = px[0];
    bool varied = false;
    for (DWORD k = 0; k < (DWORD)W * H; k++) if (px[k] != first) { varied = true; break; }
    SelectObject(dc, old);
    DeleteObject(bmp);
    DeleteDC(dc);
    return ok && varied;
}

static void pump() {
    MSG msg;
    while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
}

// ------------------------------------------------------------------ main

extern "C" void start() {
    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argc < 3) {
        out("usage: fbhost.exe DLL OUTDIR [rate] [seconds] [sine Hz] [sine dB]\n");
        ExitProcess(100);
    }
    const wchar_t *dll = argv[1], *outdir = argv[2];
    float rate = argc > 3 ? (float)parse_num(argv[3]) : 48000.0f;
    float seconds = argc > 4 ? (float)parse_num(argv[4]) : 2.0f;
    float hz = argc > 5 ? (float)parse_num(argv[5]) : 1000.0f;
    float level_db = argc > 6 ? (float)parse_num(argv[6]) : -12.0f;
    make_dirs();
    {  // the command panel's files: a catalog (run.sh copies the real one in), no old clicks or states
        char *tsv = read_text(L"actions.tsv");
        if (!tsv)
            write_text(L"actions.tsv", "Start\tsong-idea\tSong idea\tA beat, chords, a bass and a melody\tb\n"
                                       "Start\tdrum-kit\tDrum kit\tThe drums a project needs\tb\n"
                                       "Mix\tmono-check\tMono check\tFold Master to mono\t\n");
        write_text(L"commands.txt", "");
        write_text(L"action_state.txt", "drum-kit running\n");
    }

    HMODULE mod = LoadLibraryW(dll);
    check("load the dll", mod != NULL);
    if (!mod) ExitProcess(1);
    typedef TFruityPlug *(_stdcall *Create)(TFruityPlugHost *, intptr_t);
    Create create = (Create)GetProcAddress(mod, "CreatePlugInstance");
    check("CreatePlugInstance exported", create != NULL);
    if (!create) ExitProcess(1);

    Host *host = new Host();
    TFruityPlug *plug = create(host, 1);
    check("plugin created", plug != NULL);
    if (!plug) ExitProcess(1);
    kvs("name", plug->Info ? plug->Info->LongName : "?");
    kv("flags", plug->Info ? plug->Info->Flags : 0);
    kv("want_idle", host->idle_mode);
    check("asks for idle calls always (FHD_WantIdle 2)", host->idle_mode == 2);
    plug->Dispatcher(FPD_SetSampleRate, 0, (intptr_t)rate);

    // audio, in real time
    const int N = 512;
    float *src = (float *)HeapAlloc(heap(), 0, N * 2 * sizeof(float));
    float *dst = (float *)HeapAlloc(heap(), 0, N * 2 * sizeof(float));
    float amp = f_pow(10.0f, level_db / 20.0f), phase = 0, step = 2.0f * 3.14159265f * hz / rate;
    long long total = (long long)(seconds * rate), done = 0, mismatched = 0, in_place_bad = 0;
    unsigned t0 = GetTickCount(), last_idle = t0;
    int idles = 0;
    while (done < total) {
        for (int i = 0; i < N; i++) {
            float v = amp * f_sin(phase);
            phase += step;
            if (phase > 6.2831853f) phase -= 6.2831853f;
            src[2 * i] = v; src[2 * i + 1] = 0.5f * v;  // R 6 dB under L
        }
        int len = N;
        plug->Eff_Render((PWAV32FS)src, (PWAV32FS)dst, len);
        for (int i = 0; i < 2 * N; i++) if (dst[i] != src[i]) mismatched++;
        if ((done / N) % 16 == 0) {  // also in place, as FL sometimes calls it
            memcpy(dst, src, N * 2 * sizeof(float));
            plug->Eff_Render((PWAV32FS)dst, (PWAV32FS)dst, len);
            for (int i = 0; i < 2 * N; i++) if (dst[i] != src[i]) in_place_bad++;
        }
        done += N;
        // keep audio time and wall time together; idle every ~20 ms
        long long due_ms = done * 1000 / (long long)rate;
        while ((long long)(GetTickCount() - t0) < due_ms) {
            if (GetTickCount() - last_idle >= 20) { plug->Idle_Public(); idles++; last_idle = GetTickCount(); pump(); }
            Sleep(1);
        }
    }
    kv("samples", done);
    kv("idles", idles);
    check("audio passes through bit for bit", mismatched == 0);
    check("in-place rendering passes through", in_place_bad == 0);

    // the meters, asked as the FL script asks
    char *m = ask(plug, "meters");
    check("meters request answered", m != nullptr);
    if (m) { kvs("meters", m); }
    char *ping = ask(plug, "meters");
    check("a second request (new id) answered", ping != nullptr);

    // the editor: open, capture, close (FL destroys the form each time), 5 times
    bool all_open = true;
    for (int k = 0; k < 5; k++) {
        HWND form = make_parent();
        plug->Dispatcher(FPD_ShowEditor, 0, (intptr_t)form);
        HWND ed = plug->EditorHandle;
        for (int j = 0; j < 10; j++) { plug->Idle_Public(); pump(); Sleep(20); }
        if (!ed || !IsWindow(ed)) all_open = false;
        if (k == 0) {
            wchar_t path[MAX_PATH * 2];
            lstrcpyW(path, outdir); lstrcatW(path, L"\\ui.bmp");
            check("editor captured (drawn, not blank)", ed && capture(ed, path));
            // the command panel: the COMMANDS tab, a hovered card, a click that writes commands.txt
            SendMessageW(ed, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(406, 21));
            for (int j = 0; j < 5; j++) { plug->Idle_Public(); pump(); Sleep(20); }
            lstrcpyW(path, outdir); lstrcatW(path, L"\\ui_commands.bmp");
            capture(ed, path);  // draws the page (its cards' places)
            SendMessageW(ed, WM_MOUSEMOVE, 0, MAKELPARAM(330, 128));
            check("command panel captured", capture(ed, path));
            SendMessageW(ed, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(200, 70));
            char *cmd = read_text(L"commands.txt"), *tsv = read_text(L"actions.tsv");
            bool ok = false;
            if (cmd && tsv) {  // "TOKEN 1 ID" with the catalog's first action
                const char *id = tsv;
                while (*id && *id != '\t') id++;
                if (*id) id++;
                const char *c = cmd;
                while (*c && *c != ' ') c++;
                ok = c[0] == ' ' && c[1] == '1' && c[2] == ' ';
                for (int i = 0; ok && id[i] != '\t'; i++) ok = c[3 + i] == id[i];
                out("command "); out(cmd);
            }
            check("a click on a card writes commands.txt", ok);
            SendMessageW(ed, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(325, 21));  // back to the meters
        }
        plug->Dispatcher(FPD_ShowEditor, 0, 0);
        DestroyWindow(form);
        pump();
        plug->Idle_Public();
    }
    check("editor opens 5 times after its form was destroyed", all_open);
    check("no dead editor handle left behind", !plug->EditorHandle || IsWindow(plug->EditorHandle));

    plug->DestroyObject();
    kv("failures", failures);
    ExitProcess(failures);
}
