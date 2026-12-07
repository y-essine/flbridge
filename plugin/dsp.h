// Metering for the flbridge plugin: peak, RMS and a 20-band spectrum of what passes through it.
// No C runtime here, so the few math functions needed are written out (accurate enough for meters).
#pragma once

static inline float f_sqrt(float x) { return _mm_cvtss_f32(_mm_sqrt_ss(_mm_set_ss(x > 0 ? x : 0))); }
static inline float f_abs(float x) { return x < 0 ? -x : x; }

static float f_log2(float x) {  // ~0.01 error: plenty for a meter
    union { float f; unsigned i; } u = {x};
    float e = (float)(int)((u.i >> 23) & 255) - 128.0f;
    u.i = (u.i & 0x7FFFFF) | 0x3F800000;
    float m = u.f;
    return e + (-0.34484843f * m + 2.02466578f) * m - 0.67487759f;
}

// power (mean square) -> dB, floored at -90
static float pow_db(float ms) { return ms < 1e-9f ? -90.0f : 10.0f * 0.30103f * f_log2(ms); }
static float amp_db(float a) { return a < 3.2e-5f ? -90.0f : 20.0f * 0.30103f * f_log2(a); }

static float f_sin(float x) {  // any x, used only to set filters up
    const float PI = 3.14159265f, TAU = 6.28318531f;
    while (x > PI) x -= TAU;
    while (x < -PI) x += TAU;
    float x2 = x * x, t = x, s = x;
    for (int k = 1; k < 8; k++) {
        t *= -x2 / (float)((2 * k) * (2 * k + 1));
        s += t;
    }
    return s;
}
static float f_cos(float x) { return f_sin(x + 1.57079633f); }

static float f_pow(float b, float e) {  // b^e for b > 0, by exp2(e * log2 b); setup only
    float y = e * f_log2(b);
    int n = (int)y;
    if ((float)n > y) n--;
    float f = y - (float)n, r = 1.0f, t = 1.0f;
    const float LN2 = 0.69314718f;
    for (int k = 1; k < 10; k++) { t *= f * LN2 / (float)k; r += t; }
    union { float f; unsigned i; } u;
    u.i = (unsigned)((n + 127) & 255) << 23;
    return r * u.f;
}

static const int BANDS = 20;
static const float BAND_LO = 40.0f, BAND_HI = 16000.0f;

struct Biquad {
    float b0 = 0, b2 = 0, a1 = 0, a2 = 0, z1 = 0, z2 = 0;
    void bandpass(float f, float q, float rate) {  // RBJ band-pass, 0 dB peak
        float w = 6.28318531f * f / rate, al = f_sin(w) / (2 * q), a0 = 1 + al;
        b0 = al / a0; b2 = -al / a0; a1 = -2 * f_cos(w) / a0; a2 = (1 - al) / a0;
        z1 = z2 = 0;
    }
    inline float run(float x) {  // transposed direct form II (b1 = 0)
        float y = b0 * x + z1;
        z1 = -a1 * y + z2;
        z2 = b2 * x - a2 * y;
        return y;
    }
};

static float f_tan(float x) { return f_sin(x) / f_cos(x); }

struct Biquad5 {  // a general biquad (transposed direct form II)
    float b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0, z1 = 0, z2 = 0;
    inline float run(float x) {
        float y = b0 * x + z1;
        z1 = b1 * x - a1 * y + z2;
        z2 = b2 * x - a2 * y;
        return y;
    }
};

// ITU-R BS.1770 K-weighting at any rate (the 48 kHz coefficients, re-derived; as libebur128 does)
static void k_weighting(Biquad5 &shelf, Biquad5 &hp, float rate) {
    const float PI = 3.14159265f;
    float f0 = 1681.97445f, G = 3.99984385f, Q = 0.70717524f;
    float K = f_tan(PI * f0 / rate), Vh = f_pow(10.0f, G / 20.0f), Vb = f_pow(Vh, 0.49966677f);
    float a0 = 1.0f + K / Q + K * K;
    shelf.b0 = (Vh + Vb * K / Q + K * K) / a0;
    shelf.b1 = 2.0f * (K * K - Vh) / a0;
    shelf.b2 = (Vh - Vb * K / Q + K * K) / a0;
    shelf.a1 = 2.0f * (K * K - 1.0f) / a0;
    shelf.a2 = (1.0f - K / Q + K * K) / a0;
    f0 = 38.1354709f; Q = 0.50032704f;
    K = f_tan(PI * f0 / rate);
    a0 = 1.0f + K / Q + K * K;
    hp.b0 = 1.0f; hp.b1 = -2.0f; hp.b2 = 1.0f;
    hp.a1 = 2.0f * (K * K - 1.0f) / a0;
    hp.a2 = (1.0f - K / Q + K * K) / a0;
    shelf.z1 = shelf.z2 = hp.z1 = hp.z2 = 0;
}

// The recorder: one frame per 100 ms of audio while on; `rec stop` writes them to listen.bin for flbridge.
static const int FRAME_VALUES = 5 + 20;  // k-weighted mean square (L+R summed), ms L, ms R, peak L, peak R, bands
static const int MAX_FRAMES = 36000;      // an hour
struct Recorder {
    volatile bool on = false;
    float *frames = nullptr;
    volatile int count = 0;
    int frame_len = 4410, pos = 0;
    float acc[FRAME_VALUES] = {};
};

struct Meters {
    // written by the audio thread, taken (and cleared) by the GUI thread: a lost block now and then is fine
    volatile float acc_sq[2] = {0, 0}, acc_peak[2] = {0, 0}, acc_band[BANDS] = {};
    volatile int acc_n = 0;
    volatile unsigned renders = 0, ticks = 0;  // how often the audio thread and the idle call came
    Biquad bands[BANDS];
    Biquad5 kshelf[2], khp[2];
    Recorder rec;
    float rate = 44100.0f;
    // smoothed, read by the window and the "meters" request (dB)
    float rms_db[2] = {-90, -90}, peak_db[2] = {-90, -90}, band_db[BANDS] = {}, band_hold[BANDS] = {};
    float ms_s[2] = {0, 0}, band_s[BANDS] = {}, hold_t[BANDS] = {};
    unsigned last_tick = 0;
    unsigned last_sound = 0;  // when the input was last above -70 dB
    // FL doesn't always tell an effect its sample rate (FPD_SetSampleRate never came on 26.1.7): measure it from
    // how many samples arrive per second, and snap to a standard rate
    volatile unsigned long long fed = 0;
    unsigned long long rate_fed0 = 0;
    unsigned rate_t0 = 0;

    Meters() { set_rate(44100.0f); for (int i = 0; i < BANDS; i++) band_db[i] = band_hold[i] = -90; }

    static float band_freq(int i) { return BAND_LO * f_pow(BAND_HI / BAND_LO, (float)i / (BANDS - 1)); }

    void set_rate(float r) {
        rate = r;
        for (int c = 0; c < 2; c++) k_weighting(kshelf[c], khp[c], r);
        rec.frame_len = (int)(r / 10.0f);
        float q = 3.0f;  // ~1/2 octave spacing over 20 bands
        for (int i = 0; i < BANDS; i++) {
            float f = band_freq(i);
            if (f > r * 0.45f) f = r * 0.45f;
            bands[i].bandpass(f, q, r);
        }
    }

    void feed(const float *lr, int n) {  // audio thread
        renders++;
        float sq[2] = {0, 0}, pk[2] = {0, 0}, bs[BANDS] = {};
        bool recording = rec.on && rec.frames;
        for (int i = 0; i < n; i++) {
            float l = lr[2 * i], r = lr[2 * i + 1];
            sq[0] += l * l; sq[1] += r * r;
            if (f_abs(l) > pk[0]) pk[0] = f_abs(l);
            if (f_abs(r) > pk[1]) pk[1] = f_abs(r);
            float m = 0.5f * (l + r) + 1e-18f;  // the offset keeps the filters out of denormals
            float kl = khp[0].run(kshelf[0].run(l + 1e-18f)), kr = khp[1].run(kshelf[1].run(r + 1e-18f));
            float *a = rec.acc;
            a[0] += kl * kl + kr * kr;
            for (int b = 0; b < BANDS; b++) {
                float y = bands[b].run(m);
                bs[b] += y * y;
                a[5 + b] += y * y;
            }
            if (recording) {
                a[1] += l * l; a[2] += r * r;
                if (f_abs(l) > a[3]) a[3] = f_abs(l);
                if (f_abs(r) > a[4]) a[4] = f_abs(r);
                if (++rec.pos >= rec.frame_len) {
                    int c = rec.count;
                    if (c < MAX_FRAMES) {
                        float *f = rec.frames + c * FRAME_VALUES, inv = 1.0f / (float)rec.pos;
                        f[0] = a[0] * inv; f[1] = a[1] * inv; f[2] = a[2] * inv; f[3] = a[3]; f[4] = a[4];
                        for (int b = 0; b < BANDS; b++) f[5 + b] = a[5 + b] * inv;
                        rec.count = c + 1;
                    }
                    rec.pos = 0;
                    for (int k = 0; k < FRAME_VALUES; k++) a[k] = 0;
                }
            } else {
                a[0] = 0;
                for (int b = 0; b < BANDS; b++) a[5 + b] = 0;
            }
        }
        acc_sq[0] += sq[0]; acc_sq[1] += sq[1];
        if (pk[0] > acc_peak[0]) acc_peak[0] = pk[0];
        if (pk[1] > acc_peak[1]) acc_peak[1] = pk[1];
        for (int b = 0; b < BANDS; b++) acc_band[b] += bs[b];
        acc_n += n;
        fed += n;
    }

    void rec_start() {  // GUI thread
        rec.on = false;
        if (!rec.frames) rec.frames = (float *)HeapAlloc(GetProcessHeap(), 0, sizeof(float) * FRAME_VALUES * MAX_FRAMES);
        rec.count = 0; rec.pos = 0;
        for (int k = 0; k < FRAME_VALUES; k++) rec.acc[k] = 0;
        rec.on = rec.frames != nullptr;
    }
    int rec_stop() { rec.on = false; return rec.count; }

    void tick() {  // GUI thread (FL's idle): fold what the audio thread gathered into the smoothed values
        ticks++;
        unsigned now = GetTickCount();
        float dt = last_tick ? (float)(now - last_tick) / 1000.0f : 0.03f;
        if (dt > 0.5f) dt = 0.5f;
        last_tick = now;
        if (!rate_t0) { rate_t0 = now; rate_fed0 = fed; }
        else if (now - rate_t0 >= 3000) {
            float measured = (float)(fed - rate_fed0) * 1000.0f / (float)(now - rate_t0);
            const float std_rates[] = {22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000};
            float best = rate, err = 1e9f;
            for (float r : std_rates) { float e = f_abs(r - measured); if (e < err) { err = e; best = r; } }
            if (measured > 8000 && err < best * 0.03f && best != rate) set_rate(best);
            rate_t0 = now; rate_fed0 = fed;
        }
        int n = acc_n;
        float sq[2] = {acc_sq[0], acc_sq[1]}, pk[2] = {acc_peak[0], acc_peak[1]}, bs[BANDS];
        for (int b = 0; b < BANDS; b++) { bs[b] = acc_band[b]; acc_band[b] = 0; }
        acc_sq[0] = acc_sq[1] = 0; acc_peak[0] = acc_peak[1] = 0; acc_n = 0;
        float k = dt / 0.3f;  // ~300 ms RMS
        if (k > 1) k = 1;
        for (int c = 0; c < 2; c++) {
            float ms = n ? sq[c] / n : 0;
            ms_s[c] += (ms - ms_s[c]) * k;
            rms_db[c] = pow_db(ms_s[c]);
            float p = amp_db(pk[c]), fall = peak_db[c] - 20.0f * dt;  // peaks fall 20 dB/s
            peak_db[c] = p > fall ? p : fall;
            if (peak_db[c] < -90) peak_db[c] = -90;
        }
        if (rms_db[0] > -70 || rms_db[1] > -70) last_sound = now;
        for (int b = 0; b < BANDS; b++) {
            float ms = n ? bs[b] / n : 0;
            float kk = ms > band_s[b] ? 0.6f : dt / 0.25f;  // fast up, ~250 ms down
            if (kk > 1) kk = 1;
            band_s[b] += (ms - band_s[b]) * kk;
            band_db[b] = pow_db(band_s[b]);
            hold_t[b] -= dt;
            if (band_db[b] >= band_hold[b] || hold_t[b] <= 0) {
                if (band_db[b] >= band_hold[b]) { band_hold[b] = band_db[b]; hold_t[b] = 0.8f; }
                else band_hold[b] -= 30.0f * dt;
            }
        }
    }
};
