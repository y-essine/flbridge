// The flbridge plugin's window: a light panel with one black screen (spectrum, L/R meters, level readout, the
// last ops from activity.log) and four flat dials (ops, rms, peak, link). Drawn in software into a 32-bit DIB:
// shapes from signed distances (anti-aliased), text through GDI.
#pragma once

static HINSTANCE g_inst;

static void ui_debug(const char *what, long long a, long long b) {  // appends to debug.txt in the script folder
    wchar_t path[MAX_PATH * 2];
    lstrcpyW(path, g_dir);
    lstrcatW(path, L"debug.txt");
    HANDLE f = CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ, NULL, OPEN_ALWAYS, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return;
    char line[160]; int n = 0;
    for (const char *p = what; *p && n < 100; p++) line[n++] = *p;
    long long v[2] = {a, b};
    for (int k = 0; k < 2; k++) {
        line[n++] = ' ';
        char t[24]; int i = 23; t[i] = 0;
        bool neg = v[k] < 0; unsigned long long u = neg ? -(unsigned long long)v[k] : (unsigned long long)v[k];
        do { t[--i] = '0' + (char)(u % 10); u /= 10; } while (u);
        if (neg) t[--i] = '-';
        for (char *q = t + i; *q; q++) line[n++] = *q;
    }
    line[n++] = '\n';
    DWORD put;
    WriteFile(f, line, n, &put, NULL);
    CloseHandle(f);
}

namespace col {
static const unsigned PANEL = 0xE7E4DD, DOT = 0xCBC7BE, INK = 0x151515, MUTED = 0x8C877E, SCREEN = 0x0F0F0F,
                      DIM = 0x2B2B2B, GLOW = 0x5A5A5A, WHITE = 0xF3F1EC, ORANGE = 0xFF5A1E, BLUE = 0x2E6BE6,
                      GREEN = 0x19B067, RING = 0xBEB9AF;
}

static const int UI_W = 560, UI_H = 334;

struct Canvas {
    unsigned *px = nullptr;
    int w = 0, h = 0;

    inline void blend(int x, int y, unsigned c, float a) {
        if (x < 0 || y < 0 || x >= w || y >= h || a <= 0) return;
        if (a >= 1) { px[y * w + x] = c; return; }
        unsigned d = px[y * w + x];
        unsigned r = (unsigned)(((c >> 16) & 255) * a + ((d >> 16) & 255) * (1 - a));
        unsigned g = (unsigned)(((c >> 8) & 255) * a + ((d >> 8) & 255) * (1 - a));
        unsigned b = (unsigned)((c & 255) * a + (d & 255) * (1 - a));
        px[y * w + x] = (r << 16) | (g << 8) | b;
    }
    void rect(int x, int y, int rw, int rh, unsigned c) {
        for (int j = y; j < y + rh; j++)
            for (int i = x; i < x + rw; i++)
                if (i >= 0 && j >= 0 && i < w && j < h) px[j * w + i] = c;
    }
    static float cov(float d) { return d < -0.5f ? 1.0f : d > 0.5f ? 0.0f : 0.5f - d; }
    void rrect(float x, float y, float rw, float rh, float r, unsigned c) {  // rounded box
        float cx = x + rw / 2, cy = y + rh / 2, hx = rw / 2 - r, hy = rh / 2 - r;
        for (int j = (int)y - 1; j <= (int)(y + rh) + 1; j++)
            for (int i = (int)x - 1; i <= (int)(x + rw) + 1; i++) {
                float qx = f_abs(i + 0.5f - cx) - hx, qy = f_abs(j + 0.5f - cy) - hy;
                float ox = qx > 0 ? qx : 0, oy = qy > 0 ? qy : 0, in = qx > qy ? qx : qy;
                float d = f_sqrt(ox * ox + oy * oy) + (in < 0 ? in : 0) - r;
                blend(i, j, c, cov(d));
            }
    }
    void disc(float cx, float cy, float r, unsigned c) {
        for (int j = (int)(cy - r) - 1; j <= (int)(cy + r) + 1; j++)
            for (int i = (int)(cx - r) - 1; i <= (int)(cx + r) + 1; i++) {
                float dx = i + 0.5f - cx, dy = j + 0.5f - cy;
                blend(i, j, c, cov(f_sqrt(dx * dx + dy * dy) - r));
            }
    }
    void ring(float cx, float cy, float r, float t, unsigned c) {
        for (int j = (int)(cy - r - t) - 1; j <= (int)(cy + r + t) + 1; j++)
            for (int i = (int)(cx - r - t) - 1; i <= (int)(cx + r + t) + 1; i++) {
                float dx = i + 0.5f - cx, dy = j + 0.5f - cy;
                blend(i, j, c, cov(f_abs(f_sqrt(dx * dx + dy * dy) - r) - t / 2));
            }
    }
    void capsule(float ax, float ay, float bx, float by, float r, unsigned c) {
        float x0 = (ax < bx ? ax : bx) - r - 1, x1 = (ax > bx ? ax : bx) + r + 1;
        float y0 = (ay < by ? ay : by) - r - 1, y1 = (ay > by ? ay : by) + r + 1;
        float vx = bx - ax, vy = by - ay, vv = vx * vx + vy * vy;
        for (int j = (int)y0; j <= (int)y1; j++)
            for (int i = (int)x0; i <= (int)x1; i++) {
                float px_ = i + 0.5f - ax, py_ = j + 0.5f - ay;
                float t = vv > 0 ? (px_ * vx + py_ * vy) / vv : 0;
                t = t < 0 ? 0 : t > 1 ? 1 : t;
                float dx = px_ - vx * t, dy = py_ - vy * t;
                blend(i, j, c, cov(f_sqrt(dx * dx + dy * dy) - r));
            }
    }
};

// ------------------------------------------------------------------ text (GDI on the same DIB)

static void fmt_db(wchar_t *out, float db) {  // "-14.2", "-inf"
    if (db <= -89) { lstrcpyW(out, L"-inf"); return; }
    int v = (int)(db * 10 + (db < 0 ? -0.5f : 0.5f));
    wchar_t t[16]; int i = 15; t[i] = 0;
    bool neg = v < 0; unsigned u = neg ? -v : v;
    t[--i] = L'0' + u % 10; u /= 10; t[--i] = L'.';
    do { t[--i] = L'0' + u % 10; u /= 10; } while (u);
    if (neg) t[--i] = L'-';
    lstrcpyW(out, t + i);
}

static void fmt_int(wchar_t *out, long long v) {
    wchar_t t[24]; int i = 23; t[i] = 0;
    bool neg = v < 0; unsigned long long u = neg ? -(unsigned long long)v : (unsigned long long)v;
    do { t[--i] = L'0' + (wchar_t)(u % 10); u /= 10; } while (u);
    if (neg) t[--i] = L'-';
    lstrcpyW(out, t + i);
}

// ------------------------------------------------------------------ activity.log (the daemon appends to it)

static const int LOG_LINES = 3;

struct ActivityLog {
    wchar_t lines[LOG_LINES][96] = {};
    long long size = -1;
    int count = 0;           // lines seen since the plugin started
    unsigned last_change = 0;
    unsigned last_poll = 0;

    void poll() {
        unsigned now = GetTickCount();
        if (now - last_poll < 200) return;
        last_poll = now;
        wchar_t path[MAX_PATH * 2];
        lstrcpyW(path, g_dir);
        lstrcatW(path, L"activity.log");
        WIN32_FILE_ATTRIBUTE_DATA fa;
        if (!GetFileAttributesExW(path, GetFileExInfoStandard, &fa)) return;
        long long sz = ((long long)fa.nFileSizeHigh << 32) | fa.nFileSizeLow;
        if (sz == size) return;
        bool first = size < 0;
        size = sz;
        HANDLE f = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
                               OPEN_EXISTING, 0, NULL);
        if (f == INVALID_HANDLE_VALUE) return;
        const long long TAIL = 2048;  // stays under a page of stack: no __chkstk without a C runtime
        LARGE_INTEGER at; at.QuadPart = sz > TAIL ? sz - TAIL : 0;
        SetFilePointerEx(f, at, NULL, FILE_BEGIN);
        char buf[TAIL + 1]; DWORD got = 0;
        ReadFile(f, buf, (DWORD)TAIL, &got, NULL);
        CloseHandle(f);
        for (int k = 0; k < LOG_LINES; k++) lines[k][0] = 0;
        int end = (int)got, k = 0;
        while (end > 0 && (buf[end - 1] == '\n' || buf[end - 1] == '\r')) end--;
        while (k < LOG_LINES && end > 0) {  // the last lines, newest into the bottom slot
            int start = end;
            while (start > 0 && buf[start - 1] != '\n') start--;
            if (start == 0 && at.QuadPart > 0) break;  // cut off by the tail window
            int e = end;
            while (e > start && buf[e - 1] == '\r') e--;
            char t[96]; int n = e - start < 95 ? e - start : 95;
            memcpy(t, buf + start, n); t[n] = 0;
            MultiByteToWideChar(CP_UTF8, 0, t, -1, lines[LOG_LINES - 1 - k], 96);
            k++;
            end = start - 1;
        }
        if (!first) { count++; last_change = now; }
    }
};

// ------------------------------------------------------------------ the command panel (commandbus.py in the daemon)
// actions.tsv: the catalog; commands.txt: our clicks ("TOKEN SEQ ID"); action_state.txt: "ID STATE text" lines.

static const int MAX_ACTS = 160, MAX_CATS = 12, MAX_STATES = 24, ID_LEN = 56;
enum { F_BEGINNER = 1, F_ADVANCED = 2, F_RESTARTS = 4, F_PLAYS = 8 };
enum { ST_NONE, ST_QUEUED, ST_RUNNING, ST_OK, ST_ERR };

struct Act {
    wchar_t cat[20], title[48], help[140];
    char id[ID_LEN];
    unsigned flags;
};
struct ActState {
    char id[ID_LEN];
    int st;
    wchar_t text[100];
};

static void utf8w(const char *s, int len, wchar_t *out, int cap) {
    int n = len > 0 ? MultiByteToWideChar(CP_UTF8, 0, s, len, out, cap - 1) : 0;
    out[n < 0 ? 0 : n] = 0;
}

static bool same(const char *a, const char *b) {
    while (*a && *a == *b) a++, b++;
    return *a == *b;
}

static long long file_time(const wchar_t *name) {
    wchar_t path[MAX_PATH * 2];
    lstrcpyW(path, g_dir);
    lstrcatW(path, name);
    WIN32_FILE_ATTRIBUTE_DATA fa;
    if (!GetFileAttributesExW(path, GetFileExInfoStandard, &fa)) return -1;
    return ((long long)fa.ftLastWriteTime.dwHighDateTime << 32 | fa.ftLastWriteTime.dwLowDateTime) ^ fa.nFileSizeLow;
}

struct Catalog {
    Act acts[MAX_ACTS];
    int n = 0;
    wchar_t cats[MAX_CATS][20];
    int ncats = 0;
    ActState states[MAX_STATES];
    int nstates = 0;
    long long mtime = -2, smtime = -2;
    unsigned last_poll = 0;

    // fields of a tab-separated line: pointers and lengths
    static int split(const char *line, const char *end, const char **f, int *len, int max, char sep) {
        int k = 0;
        const char *p = line;
        while (k < max) {
            const char *q = p;
            while (q < end && *q != sep) q++;
            f[k] = p; len[k] = (int)(q - p); k++;
            if (q >= end) break;
            p = q + 1;
        }
        return k;
    }

    void load_catalog() {
        char *d = read_file(L"actions.tsv");
        n = 0; ncats = 0;
        if (!d) return;
        for (const char *p = d; *p && n < MAX_ACTS;) {
            const char *e = p;
            while (*e && *e != '\n') e++;
            const char *f[5]; int len[5];
            const char *ee = e > p && e[-1] == '\r' ? e - 1 : e;
            int nf = split(p, ee, f, len, 5, '\t');
            if (nf < 5) { f[4] = ""; len[4] = 0; }
            if (nf >= 4 && len[1] > 0 && len[1] < ID_LEN) {
                Act &a = acts[n++];
                utf8w(f[0], len[0], a.cat, 20);
                memcpy(a.id, f[1], len[1]); a.id[len[1]] = 0;
                utf8w(f[2], len[2], a.title, 48);
                utf8w(f[3], len[3], a.help, 140);
                a.flags = 0;
                for (int i = 0; i < len[4]; i++) {
                    char c = f[4][i];
                    a.flags |= c == 'b' ? F_BEGINNER : c == 'a' ? F_ADVANCED : c == 'r' ? F_RESTARTS : c == 'p' ? F_PLAYS : 0;
                }
                int c = 0;
                while (c < ncats && lstrcmpW(cats[c], a.cat)) c++;
                if (c == ncats && ncats < MAX_CATS) lstrcpyW(cats[ncats++], a.cat);
            }
            p = *e ? e + 1 : e;
        }
        HeapFree(heap(), 0, d);
    }

    void load_states() {
        char *d = read_file(L"action_state.txt");
        nstates = 0;
        if (!d) return;
        for (const char *p = d; *p && nstates < MAX_STATES;) {
            const char *e = p;
            while (*e && *e != '\n') e++;
            const char *f[3]; int len[3];
            int k = split(p, e, f, len, 3, ' ');
            if (k >= 2 && len[0] > 0 && len[0] < ID_LEN) {
                ActState &s = states[nstates++];
                memcpy(s.id, f[0], len[0]); s.id[len[0]] = 0;
                s.st = starts(f[1], "queued") ? ST_QUEUED : starts(f[1], "running") ? ST_RUNNING
                     : starts(f[1], "ok") ? ST_OK : starts(f[1], "err") ? ST_ERR : ST_NONE;
                utf8w(k > 2 ? f[2] : "", k > 2 ? len[2] : 0, s.text, 100);
            }
            p = *e ? e + 1 : e;
        }
        HeapFree(heap(), 0, d);
    }

    void poll() {
        unsigned now = GetTickCount();
        if (now - last_poll < 150) return;
        last_poll = now;
        long long t = file_time(L"actions.tsv");
        if (t != mtime) { mtime = t; load_catalog(); }
        long long st = file_time(L"action_state.txt");
        if (st != smtime) { smtime = st; load_states(); }
    }

    const ActState *state(const char *id) const {
        for (int i = nstates - 1; i >= 0; i--)
            if (same(states[i].id, id)) return &states[i];
        return nullptr;
    }

    void mark(const char *id, int st) {  // at once, before the daemon's answer
        for (int i = 0; i < nstates; i++)
            if (same(states[i].id, id)) { states[i].st = st; states[i].text[0] = 0; return; }
        if (nstates < MAX_STATES) {
            ActState &s = states[nstates++];
            lstrcpynA(s.id, id, ID_LEN); s.st = st; s.text[0] = 0;
        }
    }

    const ActState *running() const {
        for (int i = 0; i < nstates; i++)
            if (states[i].st == ST_RUNNING) return &states[i];
        return nullptr;
    }

    const Act *find(const char *id) const {
        for (int i = 0; i < n; i++)
            if (same(acts[i].id, id)) return &acts[i];
        return nullptr;
    }
};

struct Commands {  // the last clicks, as commands.txt
    char lines[8][ID_LEN + 48];
    int count = 0;
    long long seq = 0;
    char token[24] = {};

    static int put_u64(char *out, unsigned long long v, int base) {
        char t[24]; int i = 0;
        do { int d = (int)(v % base); t[i++] = (char)(d < 10 ? '0' + d : 'a' + d - 10); v /= base; } while (v);
        for (int k = 0; k < i; k++) out[k] = t[i - 1 - k];
        out[i] = 0;
        return i;
    }

    void send(const char *id) {
        if (!token[0]) put_u64(token, GetTickCount64() * 2654435761ull ^ (unsigned long long)(uintptr_t)this, 36);
        seq++;
        if (count == 8) { for (int i = 1; i < 8; i++) lstrcpyA(lines[i - 1], lines[i]); count--; }
        char *l = lines[count++];
        int k = 0;
        for (const char *p = token; *p; p++) l[k++] = *p;
        l[k++] = ' ';
        k += put_u64(l + k, (unsigned long long)seq, 10);
        l[k++] = ' ';
        for (const char *p = id; *p && k < ID_LEN + 44; p++) l[k++] = *p;
        l[k++] = '\n'; l[k] = 0;
        char all[8 * (ID_LEN + 48)];
        int n = 0;
        for (int i = 0; i < count; i++)
            for (const char *p = lines[i]; *p; p++) all[n++] = *p;
        write_file(L"commands.txt", all, n);
    }
};

// ------------------------------------------------------------------ the window

struct Ui {
    HWND hwnd = 0;
    HDC mem = 0;
    HBITMAP bmp = 0;
    HFONT f_title = 0, f_big = 0, f_mono = 0, f_tiny = 0;
    Canvas cv;
    Meters *m = nullptr;
    ActivityLog log;
    int served = 0;
    HFONT f_card = 0;
    Catalog cat;
    Commands cmds;
    int tab = 0, cat_sel = 0, page = 0, hover = -1;
    bool tracking = false;
    enum { H_TAB, H_CAT, H_CARD, H_PAGE };
    struct Hit { short x, y, w, h; int kind, arg; };
    Hit hits[64];
    int nhits = 0;

    void hit(int x, int y, int w, int h, int kind, int arg) {
        if (nhits < 64) hits[nhits++] = {(short)x, (short)y, (short)w, (short)h, kind, arg};
    }
    int hit_at(int x, int y) const {
        for (int i = nhits - 1; i >= 0; i--)
            if (x >= hits[i].x && y >= hits[i].y && x < hits[i].x + hits[i].w && y < hits[i].y + hits[i].h) return i;
        return -1;
    }

    void click(int i) {
        if (i < 0) return;
        const Hit &h = hits[i];
        if (h.kind == H_TAB) tab = h.arg;
        else if (h.kind == H_CAT) { cat_sel = h.arg; page = 0; }
        else if (h.kind == H_PAGE) page += h.arg;
        else if (h.kind == H_CARD) {
            const Act &a = cat.acts[h.arg];
            cmds.send(a.id);
            cat.mark(a.id, ST_QUEUED);
        }
        if (hwnd) InvalidateRect(hwnd, NULL, FALSE);
    }

    static LRESULT CALLBACK proc(HWND h, UINT msg, WPARAM wp, LPARAM lp) {
        Ui *ui = (Ui *)GetWindowLongPtrW(h, GWLP_USERDATA);
        if (msg == WM_PAINT && ui) {
            PAINTSTRUCT ps;
            HDC dc = BeginPaint(h, &ps);
            ui->draw();
            BitBlt(dc, 0, 0, UI_W, UI_H, ui->mem, 0, 0, SRCCOPY);
            EndPaint(h, &ps);
            return 0;
        }
        if (msg == WM_PRINTCLIENT && ui) {  // a capture without showing the window (the test host uses it)
            ui->draw();
            BitBlt((HDC)wp, 0, 0, UI_W, UI_H, ui->mem, 0, 0, SRCCOPY);
            return 0;
        }
        if (ui && msg == WM_MOUSEMOVE) {
            int i = ui->hit_at((short)LOWORD(lp), (short)HIWORD(lp));
            if (!ui->tracking) {
                TRACKMOUSEEVENT t = {sizeof t, TME_LEAVE, h, 0};
                ui->tracking = TrackMouseEvent(&t) != 0;
            }
            if (i != ui->hover) { ui->hover = i; InvalidateRect(h, NULL, FALSE); }
            return 0;
        }
        if (ui && msg == WM_MOUSELEAVE) {
            ui->tracking = false;
            if (ui->hover != -1) { ui->hover = -1; InvalidateRect(h, NULL, FALSE); }
            return 0;
        }
        if (ui && msg == WM_LBUTTONDOWN) {
            ui->click(ui->hit_at((short)LOWORD(lp), (short)HIWORD(lp)));
            return 0;
        }
        if (ui && msg == WM_MOUSEWHEEL && ui->tab == 1) {
            ui->page += (short)HIWORD(wp) < 0 ? 1 : -1;  // draw() keeps it in range
            InvalidateRect(h, NULL, FALSE);
            return 0;
        }
        if (ui && msg == WM_SETCURSOR && LOWORD(lp) == HTCLIENT && ui->hover >= 0) {
            SetCursor(LoadCursorW(NULL, (LPCWSTR)IDC_HAND));
            return TRUE;
        }
        if (msg == WM_ERASEBKGND) return 1;
        if (msg == WM_NCDESTROY && ui) ui->hwnd = 0;  // FL destroys its plugin window (and ours in it) on close
        return DefWindowProcW(h, msg, wp, lp);
    }

    static HFONT font(int px, int weight, const wchar_t *face, const wchar_t *fallback) {
        HFONT f = CreateFontW(-px, 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET, OUT_TT_PRECIS, CLIP_DEFAULT_PRECIS,
                              ANTIALIASED_QUALITY, DEFAULT_PITCH, face);
        // GDI substitutes silently: check that we got the face we asked for
        HDC dc = GetDC(0);
        HGDIOBJ old = SelectObject(dc, f);
        wchar_t got[64] = {};
        GetTextFaceW(dc, 64, got);
        SelectObject(dc, old);
        ReleaseDC(0, dc);
        if (lstrcmpiW(got, face) != 0 && fallback) {
            DeleteObject(f);
            f = CreateFontW(-px, 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET, OUT_TT_PRECIS, CLIP_DEFAULT_PRECIS,
                            ANTIALIASED_QUALITY, DEFAULT_PITCH, fallback);
        }
        return f;
    }

    void create(HWND parent) {
        static bool registered = false;
        if (!registered) {
            WNDCLASSW wc = {};
            wc.lpfnWndProc = proc;
            wc.hInstance = g_inst;
            wc.lpszClassName = L"flbridge_ui";
            wc.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_ARROW);
            if (!RegisterClassW(&wc)) ui_debug("RegisterClass failed", (long long)GetLastError(), 0);
            registered = true;
        }
        hwnd = CreateWindowExW(0, L"flbridge_ui", L"flbridge", WS_CHILD | WS_CLIPSIBLINGS, 0, 0, UI_W, UI_H, parent,
                               NULL, g_inst, NULL);
        if (!hwnd) {  // FL then says "Invalid editor window handle" (seen once)
            ui_debug("CreateWindow failed (error, parent)", (long long)GetLastError(), (long long)(intptr_t)parent);
            return;
        }
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, (LONG_PTR)this);
        if (mem) { DeleteDC(mem); mem = 0; }
        if (bmp) { DeleteObject(bmp); bmp = 0; }
        BITMAPINFO bi = {};
        bi.bmiHeader.biSize = sizeof(bi.bmiHeader);
        bi.bmiHeader.biWidth = UI_W;
        bi.bmiHeader.biHeight = -UI_H;  // top-down
        bi.bmiHeader.biPlanes = 1;
        bi.bmiHeader.biBitCount = 32;
        HDC dc = GetDC(hwnd);
        mem = CreateCompatibleDC(dc);
        void *bits = nullptr;
        bmp = CreateDIBSection(dc, &bi, DIB_RGB_COLORS, &bits, NULL, 0);
        ReleaseDC(hwnd, dc);
        SelectObject(mem, bmp);
        SetBkMode(mem, TRANSPARENT);
        cv.px = (unsigned *)bits; cv.w = UI_W; cv.h = UI_H;
        if (f_title) return;  // fonts are kept across windows
        f_title = font(19, FW_BOLD, L"Space Grotesk", L"Liberation Sans");
        f_big = font(34, FW_MEDIUM, L"Space Grotesk", L"Liberation Sans");
        f_mono = font(11, FW_NORMAL, L"JetBrainsMono NF", L"Liberation Mono");
        f_tiny = font(10, FW_NORMAL, L"JetBrainsMono NF", L"Liberation Mono");
        f_card = font(13, FW_MEDIUM, L"Space Grotesk", L"Liberation Sans");
    }

    void show(HWND parent, Meters *meters) {
        m = meters;
        if (hwnd && !IsWindow(hwnd)) hwnd = 0;
        if (!parent) {  // hide, and take it out of FL's window, which FL may destroy next
            if (hwnd) { ShowWindow(hwnd, SW_HIDE); SetParent(hwnd, NULL); }
            return;
        }
        if (!hwnd) create(parent);
        else SetParent(hwnd, parent);
        if (hwnd) ShowWindow(hwnd, SW_SHOW);
    }

    void destroy() {
        if (hwnd) DestroyWindow(hwnd);
        if (mem) DeleteDC(mem);
        if (bmp) DeleteObject(bmp);
        HFONT fs[] = {f_title, f_big, f_mono, f_tiny, f_card};
        for (HFONT f : fs) if (f) DeleteObject(f);
        hwnd = 0; mem = 0; bmp = 0;
    }

    void tick(int served_) {
        served = served_;
        log.poll();
        cat.poll();
        if (hwnd && IsWindowVisible(hwnd)) InvalidateRect(hwnd, NULL, FALSE);
    }

    // ---------------------------------------------------------------- drawing

    void text(int x, int y, const wchar_t *s, HFONT f, unsigned c, UINT align = TA_LEFT) {
        SelectObject(mem, f);
        SetTextColor(mem, RGB((c >> 16) & 255, (c >> 8) & 255, c & 255));
        SetTextAlign(mem, align | TA_TOP);
        TextOutW(mem, x, y, s, lstrlenW(s));
    }

    static float norm(float db, float lo, float hi) {
        float v = (db - lo) / (hi - lo);
        return v < 0 ? 0 : v > 1 ? 1 : v;
    }

    void dial(float cx, float cy, unsigned body, unsigned notch, float v, const wchar_t *label, const wchar_t *val) {
        cv.disc(cx + 1.5f, cy + 2.5f, 24, 0xD3CFC6);  // a soft shadow on the panel
        cv.disc(cx, cy, 24, body);
        if (body == col::WHITE) cv.ring(cx, cy, 23.5f, 1.2f, col::RING);
        float a = -2.356f + 4.712f * v;  // -135..+135 degrees, 0 = up
        float sx = f_sin(a), cy_ = -f_cos(a);
        cv.capsule(cx + sx * 8, cy + cy_ * 8, cx + sx * 17, cy + cy_ * 17, 2.2f, notch);
        text((int)cx, (int)cy + 31, label, f_tiny, col::MUTED, TA_CENTER);
        text((int)cx, (int)cy + 44, val, f_mono, col::INK, TA_CENTER);
    }

    void box(int x, int y, int w, int h, const wchar_t *s, HFONT f, unsigned c, UINT flags) {
        SelectObject(mem, f);
        SetTextColor(mem, RGB((c >> 16) & 255, (c >> 8) & 255, c & 255));
        SetTextAlign(mem, TA_LEFT | TA_TOP);
        RECT r = {x, y, x + w, y + h};
        DrawTextW(mem, s, -1, &r, flags | DT_NOPREFIX);
    }

    void tab_button(int x, int w, int which, const wchar_t *label) {
        bool on = tab == which, hov = hover >= 0 && hits[hover].kind == H_TAB && hits[hover].arg == which;
        cv.rrect(x, 11, w, 21, 10.5f, on ? col::INK : hov ? 0xD8D4CB : 0xDDD9D0);
        text(x + w / 2, 15, label, f_tiny, on ? col::WHITE : col::INK, TA_CENTER);
        hit(x, 11, w, 21, H_TAB, which);
    }

    void draw() {
        unsigned now = GetTickCount();
        bool linked = log.last_change && now - log.last_change < 8000;
        nhits = 0;
        // panel and dot grid
        cv.rect(0, 0, UI_W, UI_H, col::PANEL);
        for (int y = 6; y < UI_H; y += 12)
            for (int x = 6; x < UI_W; x += 12) cv.rect(x, y, 1, 1, col::DOT);
        // header
        text(18, 10, L"flbridge", f_title, col::INK);
        text(108, 17, L"fb-1  control bridge", f_tiny, col::MUTED);
        tab_button(292, 66, 0, L"METERS");
        tab_button(364, 84, 1, L"COMMANDS");
        text(UI_W - 44, 15, linked ? L"link" : L"idle", f_tiny, col::MUTED, TA_RIGHT);
        if (linked) cv.disc(UI_W - 30, 21, 5, col::ORANGE);
        else cv.ring(UI_W - 30, 21, 4.5f, 1.4f, col::MUTED);
        if (tab == 1) draw_commands(now);
        else draw_meters();
        if (hover >= nhits) hover = -1;
    }

    void flag_dots(int x, int y, unsigned flags) {  // right to left: easy (green), sound (orange), restarts FL (blue)
        if (flags & F_BEGINNER) { cv.disc(x, y, 3, col::GREEN); x -= 9; }
        if (flags & F_PLAYS) { cv.disc(x, y, 3, col::ORANGE); x -= 9; }
        if (flags & F_RESTARTS) { cv.disc(x, y, 3, col::BLUE); }
    }

    void draw_commands(unsigned now) {
        const int SX = 16, SY = 42, SW = UI_W - 32, SH = UI_H - SY - 14;
        cv.rrect(SX, SY, SW, SH, 12, col::SCREEN);
        if (cat.n == 0) {
            text(UI_W / 2, SY + 100, L"no actions yet", f_card, col::WHITE, TA_CENTER);
            text(UI_W / 2, SY + 124, L"the flbridge daemon writes them here: is it running?", f_mono, col::GLOW, TA_CENTER);
            text(UI_W / 2, SY + 142, L"systemctl --user start flbridge", f_mono, col::GLOW, TA_CENTER);
            return;
        }
        if (cat_sel >= cat.ncats) cat_sel = 0;
        // categories
        for (int c = 0; c < cat.ncats; c++) {
            int y = SY + 12 + c * 22;
            bool on = c == cat_sel, hov = hover >= 0 && hits[hover].kind == H_CAT && hits[hover].arg == c;
            if (on || hov) cv.rrect(SX + 8, y - 3, 104, 20, 6, on ? 0x262626 : 0x1A1A1A);
            if (on) cv.disc(SX + 18, y + 7, 3, col::ORANGE);
            text(SX + 28, y, cat.cats[c], f_mono, on ? col::WHITE : hov ? 0xBDBDBD : col::GLOW);
            hit(SX + 8, y - 3, 104, 20, H_CAT, c);
        }
        cv.rect(SX + 120, SY + 12, 1, SH - 44, col::DIM);
        // cards: two columns, four rows a page
        int in_cat[MAX_ACTS], k = 0;
        for (int i = 0; i < cat.n; i++)
            if (!lstrcmpW(cat.acts[i].cat, cat.cats[cat_sel])) in_cat[k++] = i;
        const int PER = 8, GX = SX + 130, GY = SY + 10, CW = (SX + SW - 10 - GX - 8) / 2, CH = 52, GAP = 5;
        int pages = (k + PER - 1) / PER;
        if (page >= pages) page = pages - 1;
        if (page < 0) page = 0;
        for (int j = 0; j < PER && page * PER + j < k; j++) {
            const Act &a = cat.acts[in_cat[page * PER + j]];
            int x = GX + (j % 2) * (CW + 8), y = GY + (j / 2) * (CH + GAP);
            bool hov = hover >= 0 && hits[hover].kind == H_CARD && hits[hover].arg == in_cat[page * PER + j];
            const ActState *st = cat.state(a.id);
            int s = st ? st->st : ST_NONE;
            bool busy = s == ST_RUNNING || s == ST_QUEUED;
            if (busy) cv.rrect(x - 1.5f, y - 1.5f, CW + 3, CH + 3, 9.5f, s == ST_RUNNING ? col::ORANGE : col::GLOW);
            cv.rrect(x, y, CW, CH, 8, hov ? 0x2A2A2A : 0x1C1C1C);
            unsigned tc = col::WHITE;
            if (s == ST_RUNNING) {  // a dot that breathes
                float t = (float)(now % 900) / 900.0f, a2 = t < 0.5f ? t * 2 : 2 - t * 2;
                cv.disc(x + 13, y + 15, 3.5f, a2 > 0.5f ? col::ORANGE : 0x7A3015);
            }
            box(x + (s == ST_RUNNING ? 22 : 10), y + 6, CW - 44, 18, a.title, f_card, tc, DT_SINGLELINE | DT_END_ELLIPSIS);
            if (s == ST_ERR) box(x + 10, y + 24, CW - 18, 26, st->text, f_tiny, col::ORANGE, DT_WORDBREAK | DT_END_ELLIPSIS);
            else if (s == ST_OK) {
                cv.disc(x + CW - 12, y + 13, 4, col::GREEN);
                wchar_t done[48]; lstrcpyW(done, L"done  "); lstrcatW(done, st->text);
                box(x + 10, y + 24, CW - 18, 22, done, f_tiny, col::GREEN, DT_SINGLELINE);
            } else box(x + 10, y + 24, CW - 18, 26, s == ST_QUEUED ? L"queued" : s == ST_RUNNING ? L"running" : a.help,
                       f_tiny, busy ? col::ORANGE : 0x9A9A9A, DT_WORDBREAK | DT_END_ELLIPSIS);
            if (s != ST_OK) flag_dots(x + CW - 12, y + 13, a.flags);
            hit(x, y, CW, CH, H_CARD, in_cat[page * PER + j]);
        }
        // pager
        int py = GY + 4 * (CH + GAP) + 3;
        if (pages > 1) {
            wchar_t pg[24], t[12];
            fmt_int(pg, page + 1); lstrcatW(pg, L" / "); fmt_int(t, pages); lstrcatW(pg, t);
            int cx = SX + SW - 60;
            text(cx, py, pg, f_tiny, col::GLOW, TA_CENTER);
            if (page > 0) { text(cx - 34, py - 2, L"\u2039", f_mono, col::WHITE, TA_CENTER); hit(cx - 46, py - 4, 24, 18, H_PAGE, -1); }
            if (page < pages - 1) { text(cx + 34, py - 2, L"\u203A", f_mono, col::WHITE, TA_CENTER); hit(cx + 22, py - 4, 24, 18, H_PAGE, 1); }
        }
        // legend
        int lx = GX;
        cv.disc(lx + 3, py + 6, 3, col::GREEN); text(lx + 10, py, L"easy", f_tiny, col::GLOW);
        cv.disc(lx + 48, py + 6, 3, col::ORANGE); text(lx + 55, py, L"makes sound", f_tiny, col::GLOW);
        cv.disc(lx + 130, py + 6, 3, col::BLUE); text(lx + 137, py, L"restarts FL", f_tiny, col::GLOW);
        // status: what runs, else the last activity line
        cv.rect(SX + 14, SY + SH - 23, SW - 28, 1, col::DIM);
        const ActState *r = cat.running();
        wchar_t line[160];
        if (r) {
            const Act *a = cat.find(r->id);
            lstrcpyW(line, L"\u25B6 ");
            lstrcatW(line, a ? a->title : L"running");
            lstrcatW(line, L"\u2026");
        } else lstrcpynW(line, log.lines[LOG_LINES - 1][0] ? log.lines[LOG_LINES - 1] : L"click a card to run it", 160);
        box(SX + 16, SY + SH - 19, SW - 32, 14, line, f_mono, r ? col::ORANGE : col::WHITE, DT_SINGLELINE | DT_END_ELLIPSIS);
    }

    void draw_meters() {
        Meters &mt = *m;
        unsigned now = GetTickCount();
        bool linked = log.last_change && now - log.last_change < 8000;

        // the screen
        const int SX = 16, SY = 42, SW = UI_W - 32, SH = 190;
        cv.rrect(SX, SY, SW, SH, 12, col::SCREEN);
        // spectrum: segmented columns, peak hold in orange
        const int BX = SX + 16, BY = SY + 16, BH = 96, BW = 9, GAP = 4;
        for (int b = 0; b < BANDS; b++) {
            int x = BX + b * (BW + GAP);
            float v = norm(mt.band_db[b] + 6, -60, 0), hv = norm(mt.band_hold[b] + 6, -60, 0);
            int segs = BH / 4, lit = (int)(v * segs + 0.5f), hold = (int)(hv * segs + 0.5f);
            for (int s = 0; s < segs; s++) {
                int y = BY + BH - (s + 1) * 4;
                unsigned c = s < lit ? col::WHITE : col::DIM;
                if (s == hold - 1 && hold > lit) c = col::ORANGE;
                cv.rect(x, y, BW, 3, c);
            }
        }
        const wchar_t *fl[] = {L"40", L"160", L"640", L"2.5k", L"10k"};
        int fb[] = {0, 5, 10, 15, 19};
        for (int i = 0; i < 5; i++) text(BX + fb[i] * (BW + GAP) + BW / 2, BY + BH + 5, fl[i], f_tiny, col::GLOW, TA_CENTER);

        // L/R meters and the level readout
        const int MX = SX + 296, MY = SY + 18;
        const wchar_t *ch[] = {L"L", L"R"};
        for (int c = 0; c < 2; c++) {
            int y = MY + c * 16;
            text(MX, y - 2, ch[c], f_tiny, col::GLOW);
            float v = norm(mt.rms_db[c], -48, 0), pv = norm(mt.peak_db[c], -48, 0);
            int segs = 26, lit = (int)(v * segs + 0.5f), pk = (int)(pv * segs + 0.5f);
            for (int s = 0; s < segs; s++) {
                bool hot = s >= segs - 3;
                unsigned cc = s < lit ? (hot ? col::ORANGE : col::WHITE) : col::DIM;
                if (s == pk - 1 && pk > lit) cc = hot ? col::ORANGE : col::GLOW;
                cv.rect(MX + 14 + s * 7, y, 5, 10, cc);
            }
        }
        wchar_t t[32], u[32];
        float rms = mt.rms_db[0] > mt.rms_db[1] ? mt.rms_db[0] : mt.rms_db[1];
        float pk = mt.peak_db[0] > mt.peak_db[1] ? mt.peak_db[0] : mt.peak_db[1];
        fmt_db(t, rms);
        text(MX, MY + 40, t, f_big, col::WHITE);
        text(MX + 2, MY + 82, L"db rms", f_tiny, col::GLOW);
        fmt_db(u, pk);
        text(SX + SW - 18, MY + 52, u, f_mono, pk > -1 ? col::ORANGE : col::WHITE, TA_RIGHT);
        text(SX + SW - 18, MY + 82, L"peak", f_tiny, col::GLOW, TA_RIGHT);

        // the last ops
        cv.rect(SX + 14, SY + 134, SW - 28, 1, col::DIM);
        for (int i = 0; i < LOG_LINES; i++) {
            const wchar_t *s = log.lines[i][0] ? log.lines[i] : (i == LOG_LINES - 1 ? L"waiting for ops" : L"");
            text(SX + 16, SY + 140 + i * 15, s, f_mono, i == LOG_LINES - 1 ? col::WHITE : col::GLOW);
        }

        // dials
        const float DY = 270;
        wchar_t v1[16], v2[16], v3[16];
        fmt_int(v1, log.count);
        fmt_db(v2, rms);
        fmt_db(v3, pk);
        dial(62, DY, col::BLUE, col::WHITE, (float)(log.count % 24) / 23.0f, L"ops", v1);
        dial(182, DY, col::GREEN, col::WHITE, norm(rms, -60, 0), L"rms", v2);
        dial(302, DY, col::WHITE, col::INK, norm(pk, -60, 0), L"peak", v3);
        dial(422, DY, col::ORANGE, col::WHITE, linked ? 1.0f : 0.0f, L"link", linked ? L"on" : L"idle");
        // the small print
        wchar_t sr[24];
        fmt_int(sr, (long long)(mt.rate / 100));
        int n = lstrlenW(sr);  // "441" -> "44.1"
        if (n >= 2) { sr[n + 1] = 0; sr[n] = sr[n - 1]; sr[n - 1] = L'.'; }
        lstrcatW(sr, L" khz");
        text(UI_W - 18, DY - 18, L"fb-1", f_tiny, col::INK, TA_RIGHT);
        text(UI_W - 18, DY - 4, sr, f_tiny, col::MUTED, TA_RIGHT);
        text(UI_W - 18, DY + 10, L"made on linux", f_tiny, col::MUTED, TA_RIGHT);
    }
};
