"""Small Win32 helpers: monitor layout, finding game windows, moving them.

On non-Windows systems the functions fall back to a fake single 1920x1080
monitor and do nothing, so the menus can be tried anywhere.
"""
import sys
import ctypes

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    try:  # get real pixel sizes on scaled displays
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    MonitorEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                         ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    WndEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.restype = ctypes.c_long
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM,
        ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
    user32.SendMessageTimeoutW.restype = ctypes.c_size_t

GWL_STYLE = -16
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SW_HIDE = 0
SW_SHOW = 5
WM_SETFOCUS = 0x0007
WM_ACTIVATE = 0x0006
WM_ACTIVATEAPP = 0x001C
WM_NCACTIVATE = 0x0086
WA_ACTIVE = 1
SMTO_ABORTIFHUNG = 0x0002
TH32CS_SNAPPROCESS = 0x2


def monitors():
    """List of (x, y, w, h) for each connected display, primary first, then left to right."""
    if not IS_WINDOWS:
        return [(0, 0, 1920, 1080)]
    found = []

    def cb(hmon, hdc, rect, data):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        r = info.rcMonitor
        found.append(((r.left, r.top, r.right - r.left, r.bottom - r.top), info.dwFlags & 1))
        return True

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(cb), 0)
    found.sort(key=lambda m: (not m[1], m[0][0], m[0][1]))
    return [m[0] for m in found] or [(0, 0, 1920, 1080)]


def virtual_screen():
    """Bounding box (x, y, w, h) covering every display."""
    mons = monitors()
    x0 = min(m[0] for m in mons)
    y0 = min(m[1] for m in mons)
    x1 = max(m[0] + m[2] for m in mons)
    y1 = max(m[1] + m[3] for m in mons)
    return x0, y0, x1 - x0, y1 - y0


def _process_tree(root_pid):
    """root_pid plus all of its child processes (the bootstrapper may spawn the game)."""
    pids = {root_pid}
    if not IS_WINDOWS:
        return pids
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (0, -1):
        return pids
    try:
        parents = []
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            parents.append((entry.th32ProcessID, entry.th32ParentProcessID))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    changed = True
    while changed:
        changed = False
        for pid, ppid in parents:
            if ppid in pids and pid not in pids:
                pids.add(pid)
                changed = True
    return pids


def find_main_window(root_pid):
    """Largest visible titled window owned by the process or its children, or None."""
    if not IS_WINDOWS:
        return None
    pids = _process_tree(root_pid)
    best = [None, 0]

    def cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            if cls.value == "CoDBlackOps":       # the game window itself: always the one
                best[0], best[1] = hwnd, 1 << 62
                return False
            if cls.value in ("ConsoleWindowClass", "#32770"):   # Plutonium console, message boxes
                return True
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > best[1]:
                best[0], best[1] = hwnd, area
        return True

    user32.EnumWindows(WndEnumProc(cb), 0)
    return best[0]


def force_active(hwnd):
    """Reassert activation without stealing the real foreground window from another player."""
    if not IS_WINDOWS or not hwnd:
        return
    # A hung game must not freeze the launcher and the other players' controller feed.
    for msg, wp in ((WM_NCACTIVATE, 1), (WM_ACTIVATEAPP, 1),
                    (WM_ACTIVATE, WA_ACTIVE), (WM_SETFOCUS, 0)):
        user32.SendMessageTimeoutW(hwnd, msg, wp, 0, SMTO_ABORTIFHUNG, 50, None)


def place_borderless(hwnd, rect):
    """Strip the title bar and borders, then move and size the window to rect (x, y, w, h)."""
    if not IS_WINDOWS or not hwnd:
        return
    style = user32.GetWindowLongW(hwnd, GWL_STYLE)
    style &= ~(WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)
    user32.SetWindowLongW(hwnd, GWL_STYLE, style)
    x, y, w, h = rect
    user32.SetWindowPos(hwnd, None, x, y, w, h,
                        SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)


def show_topmost(hwnd, rect):
    if not IS_WINDOWS or not hwnd:
        return
    x, y, w, h = rect
    user32.ShowWindow(hwnd, SW_SHOW)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_SHOWWINDOW)
    user32.SetForegroundWindow(hwnd)


def hide(hwnd):
    if IS_WINDOWS and hwnd:
        user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE)
        user32.ShowWindow(hwnd, SW_HIDE)


def move_window(hwnd, rect):
    if IS_WINDOWS and hwnd:
        x, y, w, h = rect
        user32.SetWindowPos(hwnd, None, x, y, w, h, SWP_NOZORDER | SWP_SHOWWINDOW)
