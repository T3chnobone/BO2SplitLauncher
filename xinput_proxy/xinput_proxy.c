/*
 * BO2 Split Launcher - stand-in xinput1_3.dll
 *
 * Each game copy started by the launcher has BO2SPLIT_SLOT=1..8 in its environment.
 * For those copies this DLL ignores real XInput and reports exactly one controller,
 * as pad 0, whose state the launcher writes into the shared memory "BO2SplitPads".
 * The launcher reads every controller (more than 4 work, through SDL) and so each
 * copy only sees its own player's pad.
 *
 * It also keeps the game window believing it has focus, so all copies take input
 * at the same time (set BO2SPLIT_FAKEFOCUS=0 to turn that off).
 *
 * Without BO2SPLIT_SLOT (the game started normally) every call is passed to the
 * real system xinput1_3.dll, so leaving this file in place is harmless.
 */
#include <windows.h>
#include <stdio.h>
#include <stdarg.h>

#define ERROR_DEVICE_NOT_CONNECTED_ 1167
#define ERROR_EMPTY_ 4306
#define MAX_PADS 8
#define SHARED_NAME "BO2SplitPads"
#define SHARED_MAGIC 0x50533242u /* "B2SP" */

#pragma pack(push, 1)
typedef struct {
    WORD wButtons;
    BYTE bLeftTrigger, bRightTrigger;
    SHORT sThumbLX, sThumbLY, sThumbRX, sThumbRY;
} XGAMEPAD;
typedef struct { DWORD dwPacketNumber; XGAMEPAD Gamepad; } XSTATE;
typedef struct { WORD wLeftMotorSpeed, wRightMotorSpeed; } XVIBRATION;
typedef struct { BYTE Type, SubType; WORD Flags; XGAMEPAD Gamepad; XVIBRATION Vibration; } XCAPS;
typedef struct { BYTE BatteryType, BatteryLevel; } XBATTERY;

typedef struct {
    DWORD connected;
    DWORD packet;
    XGAMEPAD pad;
    WORD rumbleLow, rumbleHigh;
} SHARED_PAD;                      /* 24 bytes */
typedef struct {
    DWORD magic;
    DWORD version;
    SHARED_PAD pads[MAX_PADS];
} SHARED;
#pragma pack(pop)
_Static_assert(sizeof(SHARED_PAD) == 24, "shared pad layout must match launcher.py");
_Static_assert(sizeof(SHARED) == 200, "shared mapping layout must match launcher.py");

typedef DWORD (WINAPI *GetState_t)(DWORD, XSTATE *);
typedef DWORD (WINAPI *SetState_t)(DWORD, XVIBRATION *);
typedef DWORD (WINAPI *GetCaps_t)(DWORD, DWORD, XCAPS *);
typedef void  (WINAPI *Enable_t)(BOOL);
typedef DWORD (WINAPI *DSound_t)(DWORD, GUID *, GUID *);
typedef DWORD (WINAPI *Battery_t)(DWORD, BYTE, XBATTERY *);
typedef DWORD (WINAPI *Keystroke_t)(DWORD, DWORD, void *);

static int g_slot = -1;           /* -1 unknown, 0 pass-through, 1..8 routed */
static HMODULE g_real;
static SHARED *g_shared;
static HANDLE g_mapping;
static LONG g_focus_started;
static int g_logged_state;

/* One small shared log tells us whether every game loaded the proxy, received its
 * slot number, opened the controller mapping and found its real game window. */
static void proxy_log(const char *fmt, ...)
{
    char path[MAX_PATH], message[512], line[700];
    DWORD n = GetEnvironmentVariableA("APPDATA", path, MAX_PATH - 40);
    if (n && n < MAX_PATH - 40) {
        lstrcatA(path, "\\BO2SplitLauncher\\proxy.log");
    } else {
        n = GetTempPathA(MAX_PATH - 40, path);
        if (!n) return;
        lstrcatA(path, "BO2SplitLauncher-proxy.log");
    }
    va_list args;
    va_start(args, fmt);
    _vsnprintf(message, sizeof(message) - 1, fmt, args);
    va_end(args);
    message[sizeof(message) - 1] = 0;
    int len = _snprintf(line, sizeof(line) - 1, "[pid=%lu] %s\r\n",
                        (unsigned long)GetCurrentProcessId(), message);
    line[sizeof(line) - 1] = 0;
    if (len < 0) return;
    if (len >= (int)sizeof(line)) len = sizeof(line) - 1;
    HANDLE f = CreateFileA(path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                           NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (f == INVALID_HANDLE_VALUE) return;
    DWORD written;
    WriteFile(f, line, (DWORD)len, &written, NULL);
    CloseHandle(f);
}

/* ------------------------------------------------------------------ helpers */

static int slot(void)
{
    if (g_slot < 0) {
        char buf[16];
        DWORD n = GetEnvironmentVariableA("BO2SPLIT_SLOT", buf, sizeof(buf));
        int v = (n == 1 && buf[0] >= '1' && buf[0] <= '9') ? buf[0] - '0' : 0;
        g_slot = (v >= 1 && v <= MAX_PADS) ? v : 0;
        if (g_slot) proxy_log("proxy loaded, routed slot %d", g_slot);
    }
    return g_slot;
}

static FARPROC real(const char *name)
{
    if (!g_real) {
        static const char *dlls[] = { "\\xinput1_3.dll", "\\xinput1_4.dll", "\\xinput9_1_0.dll" };
        char path[MAX_PATH];
        UINT len = GetSystemDirectoryA(path, MAX_PATH - 32);
        for (int i = 0; i < 3 && !g_real && len; i++) {
            path[len] = 0;
            lstrcatA(path, dlls[i]);
            g_real = LoadLibraryA(path);
        }
        if (!g_real) return NULL;
    }
    return GetProcAddress(g_real, name);
}

static SHARED_PAD *my_pad(void)
{
    static int logged_mapping;
    if (!g_shared) {
        if (!g_mapping) g_mapping = OpenFileMappingA(FILE_MAP_ALL_ACCESS, FALSE, SHARED_NAME);
        if (!g_mapping) {
            if (!logged_mapping) {
                logged_mapping = 1;
                proxy_log("slot %d could not open shared controller memory (error %lu)",
                          slot(), (unsigned long)GetLastError());
            }
            return NULL;
        }
        g_shared = (SHARED *)MapViewOfFile(g_mapping, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(SHARED));
        if (!g_shared) {
            if (!logged_mapping) {
                logged_mapping = 1;
                proxy_log("slot %d could not map shared controller memory (error %lu)",
                          slot(), (unsigned long)GetLastError());
            }
            return NULL;
        }
    }
    if (g_shared->magic != SHARED_MAGIC) {
        if (!logged_mapping) {
            logged_mapping = 1;
            proxy_log("slot %d found invalid shared controller memory", slot());
        }
        return NULL;
    }
    if (!logged_mapping) {
        logged_mapping = 1;
        proxy_log("slot %d connected to shared controller memory", slot());
    }
    return &g_shared->pads[slot() - 1];
}

/* ------------------------------------------------------------------ fake focus */

static HWND g_main;
static WNDPROC g_oldproc;

static LRESULT CALLBACK focus_proc(HWND h, UINT msg, WPARAM wp, LPARAM lp)
{
    switch (msg) {
    case WM_ACTIVATEAPP: wp = TRUE; break;
    case WM_NCACTIVATE:  wp = TRUE; break;
    case WM_ACTIVATE:
        if (LOWORD(wp) == WA_INACTIVE) wp = MAKEWPARAM(WA_ACTIVE, 0);
        break;
    case WM_KILLFOCUS: return 0;
    }
    return CallWindowProcA(g_oldproc, h, msg, wp, lp);
}

static HWND WINAPI fake_foreground(void) { return g_main ? g_main : GetForegroundWindow(); }
static HWND WINAPI fake_focus_window(void) { return g_main ? g_main : GetFocus(); }
static BOOL WINAPI fake_is_iconic(HWND hwnd) { (void)hwnd; return FALSE; }

static void patch_iat(HMODULE mod)
{
    BYTE *base = (BYTE *)mod;
    MEMORY_BASIC_INFORMATION mbi;
    if (!base || !VirtualQuery(base, &mbi, sizeof(mbi)) || mbi.State != MEM_COMMIT) return;
    if ( ((IMAGE_DOS_HEADER *)base)->e_magic != IMAGE_DOS_SIGNATURE) return;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) return;
    IMAGE_DATA_DIRECTORY dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress) return;
    FARPROC fg = GetProcAddress(GetModuleHandleA("user32.dll"), "GetForegroundWindow");
    FARPROC aw = GetProcAddress(GetModuleHandleA("user32.dll"), "GetActiveWindow");
    FARPROC fw = GetProcAddress(GetModuleHandleA("user32.dll"), "GetFocus");
    FARPROC ii = GetProcAddress(GetModuleHandleA("user32.dll"), "IsIconic");
    int patched = 0;
    for (IMAGE_IMPORT_DESCRIPTOR *d = (IMAGE_IMPORT_DESCRIPTOR *)(base + dir.VirtualAddress); d->Name; d++) {
        if (lstrcmpiA((char *)(base + d->Name), "user32.dll") != 0) continue;
        for (IMAGE_THUNK_DATA *t = (IMAGE_THUNK_DATA *)(base + d->FirstThunk); t->u1.Function; t++) {
            FARPROC f = (FARPROC)t->u1.Function;
            FARPROC replacement = NULL;
            if (f == fg || f == aw) replacement = (FARPROC)fake_foreground;
            else if (f == fw) replacement = (FARPROC)fake_focus_window;
            else if (f == ii) replacement = (FARPROC)fake_is_iconic;
            if (!replacement) continue;
            DWORD old;
            if (VirtualProtect(&t->u1.Function, sizeof(void *), PAGE_READWRITE, &old)) {
                t->u1.Function = (ULONG_PTR)replacement;
                VirtualProtect(&t->u1.Function, sizeof(void *), old, &old);
                patched++;
            }
        }
    }
    if (patched) proxy_log("slot %d patched %d foreground/focus imports", slot(), patched);
}

static BOOL CALLBACK find_window(HWND h, LPARAM lp)
{
    DWORD pid = 0;
    GetWindowThreadProcessId(h, &pid);
    if (pid != GetCurrentProcessId() || !IsWindowVisible(h) || GetWindow(h, GW_OWNER)) return TRUE;
    char class_name[64];
    if (!GetClassNameA(h, class_name, sizeof(class_name)) ||
        lstrcmpiA(class_name, "CoDBlackOps") != 0) return TRUE;
    RECT r;
    GetWindowRect(h, &r);
    if ((r.right - r.left) < 200 || (r.bottom - r.top) < 150) return TRUE;
    *(HWND *)lp = h;
    return FALSE;
}

static DWORD WINAPI focus_thread(void *unused)
{
    (void)unused;
    for (int i = 0; i < 600 && !g_main; i++) {      /* up to 5 minutes */
        HWND h = NULL;
        EnumWindows(find_window, (LPARAM)&h);
        if (h) {
            g_oldproc = (WNDPROC)SetWindowLongPtrA(h, GWLP_WNDPROC, (LONG_PTR)focus_proc);
            if (g_oldproc) {
                g_main = h;
                proxy_log("slot %d attached focus workaround to CoDBlackOps window %p", slot(), h);
            } else {
                proxy_log("slot %d could not subclass CoDBlackOps window (error %lu)",
                          slot(), (unsigned long)GetLastError());
            }
            break;
        }
        Sleep(500);
    }
    /* the game image is mapped at its fixed base 0x400000 (no relocations) */
    patch_iat((HMODULE)0x00400000);
    patch_iat(GetModuleHandleA(NULL));
    return 0;
}

static void start_fake_focus(void)
{
    char buf[8];
    DWORD n = GetEnvironmentVariableA("BO2SPLIT_FAKEFOCUS", buf, sizeof(buf));
    if (n && buf[0] == '0') return;
    if (InterlockedExchange(&g_focus_started, 1) == 0) {
        HANDLE t = CreateThread(NULL, 0, focus_thread, NULL, 0, NULL);
        if (t) CloseHandle(t);
    }
}

/* ------------------------------------------------------------------ exports */

DWORD WINAPI XInputGetState(DWORD idx, XSTATE *st)
{
    if (!slot()) {
        GetState_t f = (GetState_t)real("XInputGetState");
        return f ? f(idx, st) : ERROR_DEVICE_NOT_CONNECTED_;
    }
    start_fake_focus();
    if (!g_logged_state) {
        g_logged_state = 1;
        proxy_log("slot %d received first XInputGetState call for controller index %lu",
                  slot(), (unsigned long)idx);
    }
    SHARED_PAD *p = idx == 0 ? my_pad() : NULL;
    if (!p || !p->connected || !st) return ERROR_DEVICE_NOT_CONNECTED_;
    st->dwPacketNumber = p->packet;
    st->Gamepad = p->pad;
    return ERROR_SUCCESS;
}

DWORD WINAPI XInputGetStateEx(DWORD idx, XSTATE *st)
{
    if (!slot()) {
        GetState_t f = (GetState_t)real((const char *)100);
        return f ? f(idx, st) : XInputGetState(idx, st);
    }
    return XInputGetState(idx, st);
}

DWORD WINAPI XInputSetState(DWORD idx, XVIBRATION *v)
{
    if (!slot()) {
        SetState_t f = (SetState_t)real("XInputSetState");
        return f ? f(idx, v) : ERROR_DEVICE_NOT_CONNECTED_;
    }
    SHARED_PAD *p = idx == 0 ? my_pad() : NULL;
    if (!p || !p->connected) return ERROR_DEVICE_NOT_CONNECTED_;
    if (v) {
        p->rumbleLow = v->wLeftMotorSpeed;
        p->rumbleHigh = v->wRightMotorSpeed;
    }
    return ERROR_SUCCESS;
}

DWORD WINAPI XInputGetCapabilities(DWORD idx, DWORD flags, XCAPS *c)
{
    if (!slot()) {
        GetCaps_t f = (GetCaps_t)real("XInputGetCapabilities");
        return f ? f(idx, flags, c) : ERROR_DEVICE_NOT_CONNECTED_;
    }
    start_fake_focus();
    SHARED_PAD *p = idx == 0 ? my_pad() : NULL;
    if (!p || !p->connected || !c) return ERROR_DEVICE_NOT_CONNECTED_;
    ZeroMemory(c, sizeof(*c));
    c->Type = 1;                     /* XINPUT_DEVTYPE_GAMEPAD */
    c->SubType = 1;                  /* XINPUT_DEVSUBTYPE_GAMEPAD */
    c->Gamepad.wButtons = 0xF3FF;
    c->Gamepad.bLeftTrigger = c->Gamepad.bRightTrigger = 0xFF;
    c->Gamepad.sThumbLX = c->Gamepad.sThumbLY = (SHORT)0xFFC0;
    c->Gamepad.sThumbRX = c->Gamepad.sThumbRY = (SHORT)0xFFC0;
    c->Vibration.wLeftMotorSpeed = c->Vibration.wRightMotorSpeed = 0xFF;
    return ERROR_SUCCESS;
}

void WINAPI XInputEnable(BOOL enable)
{
    if (!slot()) {
        Enable_t f = (Enable_t)real("XInputEnable");
        if (f) f(enable);
    }
}

DWORD WINAPI XInputGetDSoundAudioDeviceGuids(DWORD idx, GUID *render, GUID *capture)
{
    if (!slot()) {
        DSound_t f = (DSound_t)real("XInputGetDSoundAudioDeviceGuids");
        return f ? f(idx, render, capture) : ERROR_DEVICE_NOT_CONNECTED_;
    }
    if (idx != 0) return ERROR_DEVICE_NOT_CONNECTED_;
    if (render) ZeroMemory(render, sizeof(GUID));
    if (capture) ZeroMemory(capture, sizeof(GUID));
    return ERROR_SUCCESS;
}

DWORD WINAPI XInputGetBatteryInformation(DWORD idx, BYTE type, XBATTERY *b)
{
    if (!slot()) {
        Battery_t f = (Battery_t)real("XInputGetBatteryInformation");
        return f ? f(idx, type, b) : ERROR_DEVICE_NOT_CONNECTED_;
    }
    if (idx != 0 || !b) return ERROR_DEVICE_NOT_CONNECTED_;
    b->BatteryType = 1;              /* wired */
    b->BatteryLevel = 3;             /* full */
    return ERROR_SUCCESS;
}

DWORD WINAPI XInputGetKeystroke(DWORD idx, DWORD reserved, void *ks)
{
    if (!slot()) {
        Keystroke_t f = (Keystroke_t)real("XInputGetKeystroke");
        return f ? f(idx, reserved, ks) : ERROR_DEVICE_NOT_CONNECTED_;
    }
    return ERROR_EMPTY_;
}

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID reserved)
{
    (void)inst; (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) DisableThreadLibraryCalls(inst);
    return TRUE;
}
