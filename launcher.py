"""BO2 Split Launcher

A gamepad-driven front end for local multiplayer with up to 8 players on one PC.
Players join a lobby, pick or create a profile (on-screen keyboard), then the
launcher starts one Black Ops II copy per player through Plutonium's LAN mode
and tiles the windows across the connected TVs, four quarters per TV. While
in the game's private match lobby, holding Back + Start on any controller opens an
overlay where each player picks their quarter before the match begins.

Keyboard works too, as one extra "pad": arrows move, Enter = A, Esc = B,
Backspace = X, Tab = Y, Space = Start, F1 = Back.
"""
import json
import hashlib
import mmap
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile

os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
os.environ.setdefault("SDL_JOYSTICK_RAWINPUT", "1")   # lets SDL see more than 4 Xbox controllers
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402
from pygame._sdl2 import controller as sdlc  # noqa: E402

import winapi  # noqa: E402
from padhub import PadHub, SdlIds, DEFAULT_PORT as PAD_HUB_PORT  # noqa: E402

APP_NAME = "BO2 Split Launcher"
APP_VERSION = "1.0.0"
UPDATE_REPO = "T3chnobone/BO2SplitLauncher"
PAD_HUB_APP = "Black Ops II"   # the name Pad Hub shows for this launcher (hub window, People page)
if winapi.IS_WINDOWS:
    DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "BO2SplitLauncher")
else:
    DATA_DIR = os.path.join(os.path.expanduser("~"), ".bo2splitlauncher")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
PROFILES_PATH = os.path.join(DATA_DIR, "profiles.json")

DEFAULT_CONFIG = {
    # Auto-detected on first run; can be changed to any full BO2 install from the main menu.
    "game_folder": "",
    "bootstrapper": r"%LOCALAPPDATA%\Plutonium\bin\plutonium-bootstrapper-win32.exe",
    "update_repo": UPDATE_REPO,
    "game_mode": "t6mp",
    "game_args": ["-nocurses", "-lan", "-offline", "-name", "{name}",
                  "+set", "r_fullscreen", "0", "+set", "r_mode", "{width}x{height}"],
    "host_extra_args": [],
    "guest_extra_args": [],
    "max_players": 8,
    "seconds_between_launches": 4,
    "seconds_to_wait_for_window": 120,
    "back_hold_seconds": 1.0,
    "launcher_windowed": False,
    "route_controllers": True,
    "fake_focus": True,
    "install_xinput_proxy_to": ["{game_folder}", "{bootstrapper_folder}"],
    "pass_couch_order": True,
    "pad_hub": True,
    "pad_hub_port": PAD_HUB_PORT,
    "pad_hub_light_bars": True,
}

MAX_NAME = 15
PLAYER_COLOURS = [(66, 135, 245), (235, 87, 87), (76, 175, 80), (255, 193, 7),
                  (171, 71, 188), (0, 188, 212), (255, 112, 67), (158, 158, 158)]
BG = (14, 17, 22)
PANEL = (28, 33, 41)
PANEL_HI = (44, 52, 64)
TEXT = (235, 238, 242)
MUTED = (140, 150, 162)
ACCENT = (255, 140, 0)

UP, DOWN, LEFT, RIGHT, A, B, X, Y, START, BACK = (
    "up", "down", "left", "right", "a", "b", "x", "y", "start", "back")


# --------------------------------------------------------------------------- storage

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def normalize_game_folder(path):
    """Expand a configured path and accept either the install folder or t6mp.exe."""
    if not isinstance(path, str):
        return ""
    path = os.path.expandvars(os.path.expanduser(path.strip().strip('"')))
    if not path:
        return ""
    if os.path.isfile(path) and os.path.basename(path).lower() in ("t6mp.exe", "t6zm.exe"):
        path = os.path.dirname(path)
    return os.path.normpath(path)


def game_folder_problem(path):
    """Return a useful error for an incomplete install, or '' when it is usable."""
    folder = normalize_game_folder(path)
    if not folder:
        return "No Black Ops II folder is selected. Choose Game folder on the main menu."
    if not os.path.isdir(folder):
        return "Game folder does not exist:\n%s" % folder
    if not os.path.isfile(os.path.join(folder, "t6mp.exe")):
        return "t6mp.exe was not found in:\n%s\nChoose the folder that contains t6mp.exe." % folder
    if not os.path.isdir(os.path.join(folder, "zone", "all")):
        return "The selected folder is missing zone\\all:\n%s\nChoose a full Black Ops II installation." % folder
    return ""


def is_game_folder(path):
    """A full Black Ops II install: t6mp.exe plus the zone data."""
    return not game_folder_problem(path)


def browse_for_game_folder(initial=""):
    """Open Windows' native folder picker without adding another dependency."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        options = {"parent": root, "title": "Select the folder containing t6mp.exe", "mustexist": True}
        initial = normalize_game_folder(initial)
        if os.path.isdir(initial):
            options["initialdir"] = initial
        return filedialog.askdirectory(**options) or None
    finally:
        root.destroy()


def find_game_folder():
    """Looks where Plutonium and Steam keep Black Ops II. Returns a folder or None."""
    candidates = []
    plu_cfg = os.path.expandvars(r"%LOCALAPPDATA%\Plutonium\config.json")
    t6 = load_json(plu_cfg, {}).get("t6Path") if os.path.exists(plu_cfg) else None
    if t6:
        candidates.append(normalize_game_folder(t6))
    libs = [r"C:\Program Files (x86)\Steam"]
    vdf = os.path.join(libs[0], "steamapps", "libraryfolders.vdf")
    try:
        with open(vdf, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.strip().split('"')
                if len(parts) >= 4 and parts[1] == "path":
                    libs.append(parts[3].replace("\\\\", "\\"))
    except OSError:
        pass
    for lib in libs:
        candidates.append(os.path.join(lib, "steamapps", "common", "Call of Duty Black Ops II"))
    return next((c for c in candidates if is_game_folder(c)), None)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_PATH, {}))
    changed = not os.path.exists(CONFIG_PATH)
    folder = normalize_game_folder(cfg.get("game_folder", ""))
    if folder != cfg.get("game_folder", ""):
        cfg["game_folder"] = folder
        changed = True
    if winapi.IS_WINDOWS and not is_game_folder(folder):
        found = find_game_folder()
        if found:
            cfg["game_folder"] = found
            changed = True
    if changed:
        save_json(CONFIG_PATH, cfg)
    return cfg


# --------------------------------------------------------------------------- GitHub updates

def version_key(value):
    """Numeric parts of versions such as v1.2.1, for release comparison."""
    match = re.search(r"\d+(?:\.\d+)*", value or "")
    if not match:
        raise ValueError("Release tag has no version number")
    return tuple(int(p) for p in match.group(0).split("."))


class GitHubUpdater:
    """Manually triggered release check, download, install and restart."""

    def __init__(self, app):
        self.app = app
        self.status = "Updates have not been checked yet"
        self.busy = False
        self.available = None    # newer release found by the last check, installed on request
        self.lock = threading.Lock()

    def set_status(self, text):
        with self.lock:
            self.status = text

    def get_status(self):
        with self.lock:
            return self.status

    def available_tag(self):
        with self.lock:
            return self.available["tag_name"] if self.available else None

    def start(self, install=False):
        """Checks GitHub, or with install=True downloads and installs the release found."""
        with self.lock:
            if self.busy:
                return
            if install and not self.available:
                install = False
            self.busy = True
            self.status = "Downloading the update..." if install else "Checking GitHub for updates..."
        target = self._install if install else self._check
        threading.Thread(target=target, name="github-update", daemon=True).start()

    def repo(self):
        repo = (self.app.cfg.get("update_repo") or UPDATE_REPO).strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise RuntimeError("update_repo must be in owner/repository form")
        return repo

    @staticmethod
    def github_json(url):
        request = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "BO2SplitLauncher/" + APP_VERSION,
        })
        with urllib.request.urlopen(request, timeout=25) as response:
            return json.load(response)

    def latest_release(self):
        try:
            release = self.github_json("https://api.github.com/repos/%s/releases/latest" % self.repo())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise RuntimeError("No published GitHub release was found") from e
            if e.code in (403, 429):
                raise RuntimeError("GitHub is limiting requests. Try again in a few minutes") from e
            raise RuntimeError("GitHub returned HTTP %d" % e.code) from e
        except urllib.error.URLError as e:
            raise RuntimeError("Could not reach GitHub: %s" % e.reason) from e
        if not release.get("tag_name"):
            raise RuntimeError("The GitHub release has no version tag")
        return release

    @staticmethod
    def choose_asset(release, frozen):
        assets = release.get("assets") or []
        if frozen:
            assets = [a for a in assets if a.get("name", "").lower() == "bo2splitlauncher.exe"]
        else:
            assets = [a for a in assets if a.get("name", "").lower() == "bo2splitlauncher.zip"] or [
                a for a in assets if a.get("name", "").lower().endswith(".zip")]
        if not assets:
            wanted = "BO2SplitLauncher.exe" if frozen else "BO2SplitLauncher.zip"
            raise RuntimeError("The release is missing " + wanted)
        return assets[0]

    @staticmethod
    def download_asset(asset):
        url = asset.get("browser_download_url", "")
        name = os.path.basename(asset.get("name", ""))
        if not url.startswith("https://github.com/") or not name:
            raise RuntimeError("The release has an invalid download address")
        folder = os.path.join(DATA_DIR, "updates")
        os.makedirs(folder, exist_ok=True)
        destination = os.path.join(folder, name)
        partial = destination + ".part"
        digest = hashlib.sha256()
        total = 0
        request = urllib.request.Request(url, headers={"User-Agent": "BO2SplitLauncher/" + APP_VERSION})
        try:
            with urllib.request.urlopen(request, timeout=30) as response, open(partial, "wb") as f:
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 300 * 1024 * 1024:
                        raise RuntimeError("The update is unexpectedly large")
                    digest.update(chunk)
                    f.write(chunk)
            expected = asset.get("digest") or ""
            if expected.startswith("sha256:") and digest.hexdigest().lower() != expected[7:].lower():
                raise RuntimeError("The download did not match GitHub's SHA-256 digest")
            os.replace(partial, destination)
        except Exception:
            try:
                os.remove(partial)
            except OSError:
                pass
            raise
        return destination

    @staticmethod
    def validate_executable(path):
        if os.path.getsize(path) < 10000:
            raise RuntimeError("The downloaded EXE is too small")
        with open(path, "rb") as f:
            if f.read(2) != b"MZ":
                raise RuntimeError("The downloaded file is not a Windows executable")

    @staticmethod
    def validate_source_package(path):
        """Safely unpack a release ZIP and return the folder containing launcher.py."""
        staging = os.path.join(DATA_DIR, "updates", "staging")
        shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging, exist_ok=True)
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                for name in names:
                    parts = name.replace("\\", "/").split("/")
                    if name.startswith(("/", "\\")) or ":" in name or ".." in parts:
                        raise RuntimeError("The update ZIP contains an unsafe path")
                if "launcher.py" not in names:
                    roots = {n.split("/", 1)[0] for n in names if n.endswith("/launcher.py")}
                    if len(roots) != 1:
                        raise RuntimeError("The update ZIP does not contain launcher.py")
                if archive.testzip() is not None:
                    raise RuntimeError("The update ZIP is damaged")
                archive.extractall(staging)
        except zipfile.BadZipFile as e:
            raise RuntimeError("The download is not a valid ZIP file") from e
        if os.path.isfile(os.path.join(staging, "launcher.py")):
            payload = staging
        else:
            children = [os.path.join(staging, n) for n in os.listdir(staging)]
            folders = [p for p in children if os.path.isdir(p)]
            if len(folders) != 1 or not os.path.isfile(os.path.join(folders[0], "launcher.py")):
                raise RuntimeError("Could not locate the launcher in the update ZIP")
            payload = folders[0]
        for required in ("launcher.py", "padhub.py", "winapi.py", "xinput1_3.dll"):
            if not os.path.isfile(os.path.join(payload, required)):
                raise RuntimeError("The update ZIP is missing " + required)
        return payload

    @staticmethod
    def batch_path(path):
        return os.path.abspath(path).replace("%", "%%")

    def make_restart_script(self, downloaded):
        """Create a Windows updater that waits briefly, replaces files and starts the new version."""
        if not winapi.IS_WINDOWS:
            raise RuntimeError("Automatic installation is only supported on Windows")
        folder = os.path.join(DATA_DIR, "updates")
        log = self.batch_path(os.path.join(folder, "update.log"))
        common = ["@echo off", "setlocal", "timeout /t 2 /nobreak >nul"]
        if getattr(sys, "frozen", False):
            self.validate_executable(downloaded)
            source = self.batch_path(downloaded)
            target = self.batch_path(sys.executable)
            common += [
                "set /a tries=0",
                ":copy",
                'copy /y "%s" "%s" >> "%s" 2>&1' % (source, target, log),
                "if not errorlevel 1 goto start",
                "set /a tries+=1",
                "if %tries% geq 30 goto failed",
                "timeout /t 1 /nobreak >nul",
                "goto copy",
                ":start",
                'start "" "%s"' % target,
                'del "%s" >nul 2>&1' % source,
                "goto done",
            ]
        else:
            payload = self.batch_path(self.validate_source_package(downloaded))
            install = self.batch_path(os.path.dirname(os.path.abspath(__file__)))
            python = self.batch_path(sys.executable)
            common += [
                'robocopy "%s" "%s" /E /R:2 /W:1 /NFL /NDL /NJH /NJS >> "%s" 2>&1' % (
                    payload, install, log),
                "if errorlevel 8 goto failed",
                'start "" /D "%s" "%s" "%s"' % (install, python,
                                                  self.batch_path(os.path.join(install, "launcher.py"))),
                'rmdir /s /q "%s" >nul 2>&1' % payload,
                "goto done",
            ]
        common += [
            ":failed",
            'echo Update installation failed. >> "%s"' % log,
            ":done",
            'del "%~f0" >nul 2>&1',
        ]
        script = os.path.join(folder, "install-update.bat")
        with open(script, "w", encoding="ascii", newline="\r\n") as f:
            f.write("\n".join(common) + "\n")
        return script

    @staticmethod
    def launch_restart_script(script):
        subprocess.Popen(["cmd.exe", "/c", script], cwd=DATA_DIR,
                         creationflags=0x08000000, close_fds=True)

    def _check(self):
        try:
            release = self.latest_release()
            tag = release["tag_name"]
            if version_key(tag) <= version_key(APP_VERSION):
                with self.lock:
                    self.available = None
                self.set_status("You are up to date (version %s)" % APP_VERSION)
                return
            self.choose_asset(release, bool(getattr(sys, "frozen", False)))   # fail early if missing
            with self.lock:
                self.available = release
            self.set_status("Version %s is available (you have %s)" % (tag, APP_VERSION))
        except Exception as e:
            self.set_status("Update check failed: %s" % e)
        finally:
            with self.lock:
                self.busy = False

    def _install(self):
        try:
            with self.lock:
                release = self.available
            tag = release["tag_name"]
            self.set_status("Downloading version %s..." % tag)
            asset = self.choose_asset(release, bool(getattr(sys, "frozen", False)))
            downloaded = self.download_asset(asset)
            self.set_status("Installing version %s..." % tag)
            script = self.make_restart_script(downloaded)
            self.launch_restart_script(script)
            self.set_status("Update ready. Restarting...")
            self.app.running = False
        except Exception as e:
            self.set_status("Update failed: %s" % e)
        finally:
            with self.lock:
                self.busy = False


class Profiles:
    def __init__(self):
        self.names = [p["name"] for p in load_json(PROFILES_PATH, []) if p.get("name")]

    def save(self):
        save_json(PROFILES_PATH, [{"name": n} for n in self.names])

    def exists(self, name, ignore=None):
        low = name.lower()
        return any(n.lower() == low and n != ignore for n in self.names)

    def add(self, name):
        self.names.append(name)
        self.save()

    def rename(self, old, new):
        self.names[self.names.index(old)] = new
        self.save()

    def delete(self, name):
        self.names.remove(name)
        self.save()


# --------------------------------------------------------------------------- input

class Pads:
    """Turns controller and keyboard events into (pad_id, action) pairs with key repeat."""
    REPEAT_DELAY = 0.40
    REPEAT_RATE = 0.12
    DEADZONE = 16000
    BUTTONS = {
        pygame.CONTROLLER_BUTTON_A: A, pygame.CONTROLLER_BUTTON_B: B,
        pygame.CONTROLLER_BUTTON_X: X, pygame.CONTROLLER_BUTTON_Y: Y,
        pygame.CONTROLLER_BUTTON_START: START, pygame.CONTROLLER_BUTTON_BACK: BACK,
        pygame.CONTROLLER_BUTTON_DPAD_UP: UP, pygame.CONTROLLER_BUTTON_DPAD_DOWN: DOWN,
        pygame.CONTROLLER_BUTTON_DPAD_LEFT: LEFT, pygame.CONTROLLER_BUTTON_DPAD_RIGHT: RIGHT,
    }
    KEYS = {
        pygame.K_UP: UP, pygame.K_DOWN: DOWN, pygame.K_LEFT: LEFT, pygame.K_RIGHT: RIGHT,
        pygame.K_RETURN: A, pygame.K_ESCAPE: B, pygame.K_BACKSPACE: X, pygame.K_TAB: Y,
        pygame.K_SPACE: START, pygame.K_F1: BACK,
    }
    KEYBOARD_ID = "kb"

    def __init__(self):
        sdlc.init()
        self.controllers = {}      # instance id -> Controller
        self.sdl = SdlIds()
        self.ids = {}              # instance id -> {"path", "serial"} for Pad Hub
        self.labels = {self.KEYBOARD_ID: "Keyboard"}
        self.next_label = 1
        self.held = {}             # (pad, dir) -> next repeat time
        self.stick = {}            # pad -> current stick direction or None
        self.axes = {}             # pad -> [x, y]
        self.back_down = {}        # pad -> time Back was pressed
        self.start_down = {}       # pad -> time Start was pressed
        for i in range(sdlc.get_count()):
            self._add(i)

    def _add(self, device_index):
        try:
            if not sdlc.is_controller(device_index):
                return
            c = sdlc.Controller(device_index)
            iid = c.as_joystick().get_instance_id()
        except pygame.error:
            return
        if iid in self.controllers:
            return
        self.controllers[iid] = c
        self.ids[iid] = self.sdl.ids(iid)
        self.labels[iid] = "Pad %d" % self.next_label
        self.next_label += 1

    def label(self, pad):
        return self.labels.get(pad, "Pad ?")

    def _press(self, out, pad, action, now):
        out.append((pad, action))
        if action in (UP, DOWN, LEFT, RIGHT):
            self.held[(pad, action)] = now + self.REPEAT_DELAY
        if action == BACK:
            self.back_down[pad] = now
        if action == START:
            self.start_down[pad] = now

    def _release(self, pad, action):
        self.held.pop((pad, action), None)
        if action == BACK:
            self.back_down.pop(pad, None)
        if action == START:
            self.start_down.pop(pad, None)

    def handle(self, events):
        """Returns (actions, removed_pads)."""
        now = time.monotonic()
        out, removed = [], []
        for e in events:
            if e.type == pygame.CONTROLLERDEVICEADDED:
                self._add(e.device_index)
            elif e.type == pygame.CONTROLLERDEVICEREMOVED:
                if e.instance_id in self.controllers:
                    self.controllers.pop(e.instance_id)
                    self.ids.pop(e.instance_id, None)
                    removed.append(e.instance_id)
                    for key in [k for k in self.held if k[0] == e.instance_id]:
                        self.held.pop(key)
                    self.back_down.pop(e.instance_id, None)
            elif e.type == pygame.CONTROLLERBUTTONDOWN and e.button in self.BUTTONS:
                self._press(out, e.instance_id, self.BUTTONS[e.button], now)
            elif e.type == pygame.CONTROLLERBUTTONUP and e.button in self.BUTTONS:
                self._release(e.instance_id, self.BUTTONS[e.button])
            elif e.type == pygame.CONTROLLERAXISMOTION and e.axis in (
                    pygame.CONTROLLER_AXIS_LEFTX, pygame.CONTROLLER_AXIS_LEFTY):
                ax = self.axes.setdefault(e.instance_id, [0, 0])
                ax[0 if e.axis == pygame.CONTROLLER_AXIS_LEFTX else 1] = e.value
                self._stick(out, e.instance_id, ax, now)
            elif e.type == pygame.KEYDOWN and e.key in self.KEYS:
                self._press(out, self.KEYBOARD_ID, self.KEYS[e.key], now)
            elif e.type == pygame.KEYUP and e.key in self.KEYS:
                self._release(self.KEYBOARD_ID, self.KEYS[e.key])
        for (pad, d), due in list(self.held.items()):
            if now >= due:
                out.append((pad, d))
                self.held[(pad, d)] = now + self.REPEAT_RATE
        return out, removed

    def _stick(self, out, pad, ax, now):
        x, y = ax
        d = None
        if max(abs(x), abs(y)) > self.DEADZONE:
            d = (RIGHT if x > 0 else LEFT) if abs(x) > abs(y) else (DOWN if y > 0 else UP)
        old = self.stick.get(pad)
        if d != old:
            if old:
                self.held.pop((pad, old), None)
            if d:
                self._press(out, pad, d, now)
            self.stick[pad] = d

    def combo_held(self, seconds):
        """A pad that has held Back and Start together for at least `seconds`, or None.

        A combo, because Back alone is held in game for the scoreboard."""
        now = time.monotonic()
        for pad, since in self.back_down.items():
            if pad in self.start_down and now - max(since, self.start_down[pad]) >= seconds:
                return pad
        return None

    def clear_combo(self):
        self.back_down.clear()
        self.start_down.clear()


# --------------------------------------------------------------------------- controller routing

SHARED_NAME = "BO2SplitPads"
SHARED_MAGIC = 0x50533242          # "B2SP", must match xinput_proxy.c
PAD_FMT = "<IIHBBhhhhHH"           # connected, packet, buttons, lt, rt, lx, ly, rx, ry, rumble lo/hi
PAD_SIZE = struct.calcsize(PAD_FMT)
XBUTTONS = [
    (pygame.CONTROLLER_BUTTON_DPAD_UP, 0x0001), (pygame.CONTROLLER_BUTTON_DPAD_DOWN, 0x0002),
    (pygame.CONTROLLER_BUTTON_DPAD_LEFT, 0x0004), (pygame.CONTROLLER_BUTTON_DPAD_RIGHT, 0x0008),
    (pygame.CONTROLLER_BUTTON_START, 0x0010), (pygame.CONTROLLER_BUTTON_BACK, 0x0020),
    (pygame.CONTROLLER_BUTTON_LEFTSTICK, 0x0040), (pygame.CONTROLLER_BUTTON_RIGHTSTICK, 0x0080),
    (pygame.CONTROLLER_BUTTON_LEFTSHOULDER, 0x0100), (pygame.CONTROLLER_BUTTON_RIGHTSHOULDER, 0x0200),
    (pygame.CONTROLLER_BUTTON_A, 0x1000), (pygame.CONTROLLER_BUTTON_B, 0x2000),
    (pygame.CONTROLLER_BUTTON_X, 0x4000), (pygame.CONTROLLER_BUTTON_Y, 0x8000),
]


def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


class PadBridge:
    """Shares each player's controller state with the stand-in xinput1_3.dll in their game copy.

    Slot N (1-8) in shared memory belongs to player N. The DLL inside game copy N reports
    that slot as controller 0 and nothing else, so every copy sees only its own player's pad.
    """

    def __init__(self, pads):
        self.pads = pads
        self.size = 8 + 8 * PAD_SIZE
        if winapi.IS_WINDOWS:
            self.mem = mmap.mmap(-1, self.size, tagname=SHARED_NAME)
        else:
            self.mem = mmap.mmap(-1, self.size)
        self.packets = [0] * 8
        self.last = [None] * 8
        self.rumble = [(0, 0)] * 8
        self.mem[0:8] = struct.pack("<II", SHARED_MAGIC, 1)
        self.clear()

    def clear(self):
        for i in range(8):
            self._write(i, 0, (0, 0, 0, 0, 0, 0, 0))

    def _write(self, i, connected, state):
        off = 8 + i * PAD_SIZE
        if state != self.last[i]:
            self.packets[i] += 1
            self.last[i] = state
        # keep the rumble values the game wrote
        lo, hi = struct.unpack_from("<HH", self.mem, off + PAD_SIZE - 4)
        struct.pack_into(PAD_FMT, self.mem, off, connected, self.packets[i], *state, lo, hi)

    @staticmethod
    def _axis(v, invert=False):
        if invert:   # SDL counts down as positive, XInput counts up as positive
            v = -v
        return max(-32768, min(32767, v))

    def update(self, slots, frozen=False):
        for i in range(8):
            slot = slots[i] if i < len(slots) else None
            c = self.pads.controllers.get(slot.pad) if slot else None
            if c is None:
                self._write(i, 0, (0, 0, 0, 0, 0, 0, 0))
                continue
            if frozen:   # screen picker open: game copies see an idle pad
                self._write(i, 1, (0, 0, 0, 0, 0, 0, 0))
                continue
            try:
                buttons = 0
                for b, bit in XBUTTONS:
                    if c.get_button(b):
                        buttons |= bit
                lt = max(0, c.get_axis(pygame.CONTROLLER_AXIS_TRIGGERLEFT)) * 255 // 32767
                rt = max(0, c.get_axis(pygame.CONTROLLER_AXIS_TRIGGERRIGHT)) * 255 // 32767
                state = (buttons, lt, rt,
                         self._axis(c.get_axis(pygame.CONTROLLER_AXIS_LEFTX)),
                         self._axis(c.get_axis(pygame.CONTROLLER_AXIS_LEFTY), True),
                         self._axis(c.get_axis(pygame.CONTROLLER_AXIS_RIGHTX)),
                         self._axis(c.get_axis(pygame.CONTROLLER_AXIS_RIGHTY), True))
            except pygame.error:
                self._write(i, 0, (0, 0, 0, 0, 0, 0, 0))
                continue
            self._write(i, 1, state)
            lo, hi = struct.unpack_from("<HH", self.mem, 8 + i * PAD_SIZE + PAD_SIZE - 4)
            if (lo, hi) != self.rumble[i]:
                self.rumble[i] = (lo, hi)
                try:
                    c.rumble(lo / 65535.0, hi / 65535.0, 0 if not (lo or hi) else 2000)
                except (pygame.error, AttributeError):
                    pass


def install_proxy(cfg):
    """Copies the stand-in xinput1_3.dll where the game will load it. Returns an error or ''."""
    src = resource_path("xinput1_3.dll")
    if not os.path.exists(src):
        return "xinput1_3.dll is missing next to the launcher"
    with open(src, "rb") as f:
        data = f.read()
    fields = {"game_folder": cfg["game_folder"],
              "bootstrapper_folder": os.path.dirname(os.path.expandvars(cfg["bootstrapper"]))}
    for template in cfg["install_xinput_proxy_to"]:
        folder = os.path.expandvars(template.format(**fields))
        if not os.path.isdir(folder):
            continue
        dst = os.path.join(folder, "xinput1_3.dll")
        try:
            with open(dst, "rb") as f:
                if f.read() == data:
                    continue
        except OSError:
            pass
        try:
            shutil.copyfile(src, dst)
        except OSError as e:
            return "Could not copy xinput1_3.dll to %s (%s). Run the launcher as administrator once." % (
                folder, e.strerror or e)
    return ""


# --------------------------------------------------------------------------- drawing helpers

class UI:
    def __init__(self, surface):
        self.set_surface(surface)

    def set_surface(self, surface):
        self.surface = surface
        self.s = max(0.5, surface.get_height() / 1080.0)
        self._fonts = {}

    def font(self, size, bold=False):
        key = (size, bold)
        if key not in self._fonts:
            px = int(size * self.s)
            try:
                f = pygame.font.SysFont("segoeui,arial,helvetica", px, bold=bold)
            except Exception:
                f = pygame.font.Font(None, px)
            self._fonts[key] = f
        return self._fonts[key]

    def text(self, txt, pos, size=32, colour=TEXT, bold=False, anchor="topleft"):
        img = self.font(size, bold).render(txt, True, colour)
        rect = img.get_rect(**{anchor: (int(pos[0]), int(pos[1]))})
        self.surface.blit(img, rect)
        return rect

    def box(self, rect, colour=PANEL, border=None, width=3, radius=12):
        r = pygame.Rect([int(v) for v in rect])
        pygame.draw.rect(self.surface, colour, r, border_radius=int(radius * self.s))
        if border:
            pygame.draw.rect(self.surface, border, r, max(1, int(width * self.s)),
                             border_radius=int(radius * self.s))
        return r

    def title(self, txt, hint=None):
        w = self.surface.get_width()
        self.text(txt, (w / 2, 70 * self.s), 64, bold=True, anchor="midtop")
        if hint:
            self.text(hint, (w / 2, self.surface.get_height() - 60 * self.s), 26, MUTED,
                      anchor="midbottom")

    def menu(self, items, index, top, width=640):
        w = self.surface.get_width()
        x = (w - width * self.s) / 2
        for i, label in enumerate(items):
            y = top + i * 90 * self.s
            sel = i == index
            self.box((x, y, width * self.s, 72 * self.s), PANEL_HI if sel else PANEL,
                     ACCENT if sel else None)
            self.text(label, (w / 2, y + 36 * self.s), 36, TEXT, sel, anchor="center")


# --------------------------------------------------------------------------- screens

class Screen:
    def __init__(self, app):
        self.app = app

    def on_action(self, pad, action):
        pass

    def on_pad_removed(self, pad):
        pass

    def update(self):
        pass

    def draw(self, ui):
        pass


class MainMenu(Screen):
    ITEMS = ["Play", "Profiles", "Settings", "Quit"]

    def __init__(self, app):
        super().__init__(app)
        self.index = 0

    def on_action(self, pad, action):
        if action == UP:
            self.index = (self.index - 1) % len(self.ITEMS)
        elif action == DOWN:
            self.index = (self.index + 1) % len(self.ITEMS)
        elif action in (A, START):
            choice = self.ITEMS[self.index]
            if choice == "Play":
                self.app.push(Lobby(self.app))
            elif choice == "Profiles":
                self.app.push(ProfilesScreen(self.app))
            elif choice == "Settings":
                self.app.push(SettingsScreen(self.app))
            else:
                self.app.running = False

    def draw(self, ui):
        ui.title("BLACK OPS II  -  LOCAL SPLIT", "D-pad or stick to move   A select   B back")
        ui.menu(self.ITEMS, self.index, 330 * ui.s)
        pads = len(self.app.pads.controllers)
        ui.text("%d controller%s connected   |   %d TV%s   |   up to %d players" % (
            pads, "" if pads == 1 else "s", len(self.app.monitors),
            "" if len(self.app.monitors) == 1 else "s", self.app.player_cap()),
            (ui.surface.get_width() / 2, 260 * ui.s), 28, MUTED, anchor="center")
        if self.app.message:
            ui.text(self.app.message, (ui.surface.get_width() / 2, 700 * ui.s), 28, ACCENT,
                    anchor="center")


class SettingsScreen(Screen):
    def __init__(self, app):
        super().__init__(app)
        self.index = 0

    def items(self):
        tag = self.app.updater.available_tag()
        return ["Game folder", "Install update %s" % tag if tag else "Check for updates", "Back"]

    def on_action(self, pad, action):
        items = self.items()
        if action == UP:
            self.index = (self.index - 1) % len(items)
        elif action == DOWN:
            self.index = (self.index + 1) % len(items)
        elif action == B:
            self.app.pop()
        elif action in (A, START):
            choice = items[self.index]
            if choice == "Game folder":
                self.app.push(GameFolderScreen(self.app))
            elif choice == "Check for updates":
                self.app.updater.start()
            elif choice.startswith("Install update"):
                self.app.updater.start(install=True)
            else:
                self.app.pop()

    def draw(self, ui):
        ui.title("SETTINGS", "A select   B back   |   Installing an update restarts the launcher")
        w, s = ui.surface.get_width(), ui.s
        ui.text("Version %s" % APP_VERSION, (w / 2, 175 * s), 28, MUTED, anchor="center")
        repo = self.app.cfg.get("update_repo", UPDATE_REPO)
        ui.text("GitHub: %s" % repo, (w / 2, 225 * s), 25, MUTED, anchor="center")
        status = self.app.updater.get_status()
        if len(status) > 115:
            status = status[:112] + "..."
        ui.text(status, (w / 2, 285 * s), 26, ACCENT if self.app.updater.busy else TEXT,
                anchor="center")
        ui.menu(self.items(), self.index, 390 * s)


class GameFolderScreen(Screen):
    """Lets any full BO2 installation be used, including copies outside Steam."""
    ITEMS = ["Browse for folder...", "Auto-detect", "Back"]

    def __init__(self, app):
        super().__init__(app)
        self.index = 0
        self.notice = ""

    def use_folder(self, path):
        problem = game_folder_problem(path)
        if problem:
            self.notice = "Not a full BO2 install: choose a folder containing t6mp.exe and zone\\all."
            return
        folder = normalize_game_folder(path)
        old = self.app.cfg.get("game_folder", "")
        self.app.cfg["game_folder"] = folder
        try:
            save_json(CONFIG_PATH, self.app.cfg)
        except OSError as e:
            self.app.cfg["game_folder"] = old
            self.notice = "Could not save settings: %s" % (e.strerror or e)
            return
        self.notice = "Saved. This folder will be used for every player."
        self.app.message = "Game folder saved"

    def on_action(self, pad, action):
        if action == UP:
            self.index = (self.index - 1) % len(self.ITEMS)
        elif action == DOWN:
            self.index = (self.index + 1) % len(self.ITEMS)
        elif action == B:
            self.app.pop()
        elif action in (A, START):
            choice = self.ITEMS[self.index]
            if choice == "Back":
                self.app.pop()
            elif choice == "Auto-detect":
                found = find_game_folder()
                if found:
                    self.use_folder(found)
                else:
                    self.notice = "Nothing found in Plutonium or Steam. Use Browse for any other folder."
            else:
                try:
                    chosen = browse_for_game_folder(self.app.cfg.get("game_folder", ""))
                except Exception as e:
                    self.notice = "Could not open the folder picker: %s" % e
                    return
                if chosen:
                    self.use_folder(chosen)

    def draw(self, ui):
        ui.title("GAME FOLDER", "A select   B back   |   Choose the folder containing t6mp.exe")
        w = ui.surface.get_width()
        s = ui.s
        folder = normalize_game_folder(self.app.cfg.get("game_folder", "")) or "(not selected)"
        shown = folder if len(folder) <= 100 else folder[:45] + " ... " + folder[-50:]
        ui.text("Current installation", (w / 2, 190 * s), 26, MUTED, anchor="center")
        ui.text(shown, (w / 2, 240 * s), 28, anchor="center")
        if not game_folder_problem(folder):
            ui.text("Full installation found", (w / 2, 295 * s), 26, (76, 175, 80), True,
                    anchor="center")
        else:
            ui.text("Select a full installation with t6mp.exe and zone\\all", (w / 2, 295 * s),
                    26, ACCENT, anchor="center")
        ui.menu(self.ITEMS, self.index, 400 * s)
        if self.notice:
            shown_notice = self.notice if len(self.notice) <= 110 else self.notice[:107] + "..."
            ui.text(shown_notice, (w / 2, 790 * s), 25, ACCENT, anchor="center")


class ProfilesScreen(Screen):
    def __init__(self, app):
        super().__init__(app)
        self.index = 0
        self.sub = None        # None, or [profile name, sub index, confirm_delete]

    def items(self):
        return self.app.profiles.names + ["+ New profile", "Back"]

    def on_action(self, pad, action):
        items = self.items()
        if self.sub:
            name, si, confirm = self.sub
            if confirm:
                if action == A:
                    self.app.profiles.delete(name)
                    self.sub = None
                    self.index = min(self.index, len(self.items()) - 1)
                elif action == B:
                    self.sub = None
                return
            if action in (UP, LEFT):
                self.sub[1] = (si - 1) % 3
            elif action in (DOWN, RIGHT):
                self.sub[1] = (si + 1) % 3
            elif action == B:
                self.sub = None
            elif action == A:
                if si == 0:
                    self.sub = None
                    self.app.push(Keyboard(self.app, None, "Rename profile", name,
                                           lambda t, old=name: self.app.profiles.rename(old, t),
                                           ignore=name))
                elif si == 1:
                    self.sub[2] = True
                else:
                    self.sub = None
            return
        if action == UP:
            self.index = (self.index - 1) % len(items)
        elif action == DOWN:
            self.index = (self.index + 1) % len(items)
        elif action == B:
            self.app.pop()
        elif action == A:
            choice = items[self.index]
            if choice == "Back":
                self.app.pop()
            elif choice == "+ New profile":
                self.app.push(Keyboard(self.app, None, "New profile", "", self.app.profiles.add))
            else:
                self.sub = [choice, 0, False]

    def draw(self, ui):
        ui.title("PROFILES", "A select   B back")
        items = self.items()
        first = max(0, min(self.index - 3, len(items) - 7))
        ui.menu(items[first:first + 7], self.index - first, 200 * ui.s)
        if self.sub:
            name, si, confirm = self.sub
            w, h = ui.surface.get_size()
            ui.box((w / 2 - 360 * ui.s, h / 2 - 200 * ui.s, 720 * ui.s, 400 * ui.s), PANEL, ACCENT)
            if confirm:
                ui.text("Delete %s?" % name, (w / 2, h / 2 - 40 * ui.s), 40, bold=True, anchor="center")
                ui.text("A delete   B keep", (w / 2, h / 2 + 50 * ui.s), 30, MUTED, anchor="center")
            else:
                ui.text(name, (w / 2, h / 2 - 150 * ui.s), 40, bold=True, anchor="center")
                ui.menu(["Rename", "Delete", "Cancel"], si, h / 2 - 90 * ui.s, 420)


class Keyboard(Screen):
    """On-screen keyboard. owner = the only pad allowed to type (None = any pad)."""
    ROWS = ["1234567890", "QWERTYUIOP", "ASDFGHJKL-", "ZXCVBNM_.!"]
    SPECIAL = ["SPACE", "DEL", "CAPS", "DONE"]

    def __init__(self, app, owner, heading, initial, on_done, on_cancel=None, ignore=None):
        super().__init__(app)
        self.owner = owner
        self.heading = heading
        self.value = initial
        self.on_done = on_done
        self.on_cancel = on_cancel
        self.ignore = ignore
        self.row, self.col = 1, 0
        self.caps = True
        self.error = ""

    def _key(self, r, c):
        if r < len(self.ROWS):
            ch = self.ROWS[r][c]
            return ch if self.caps else ch.lower()
        return self.SPECIAL[c]

    def _type(self, ch):
        if len(self.value) < MAX_NAME:
            self.value += ch
            self.error = ""

    def _finish(self):
        name = self.value.strip()
        if not name:
            self.error = "Type a name first"
        elif self.app.profiles.exists(name, ignore=self.ignore):
            self.error = "That name is already taken"
        else:
            self.app.pop()
            self.on_done(name)

    def on_action(self, pad, action):
        if self.owner is not None and pad != self.owner:
            return
        nrows = len(self.ROWS) + 1
        if action in (UP, DOWN):
            old = self.row
            self.row = (self.row + (-1 if action == UP else 1)) % nrows
            special_old, special_new = old == len(self.ROWS), self.row == len(self.ROWS)
            if special_new and not special_old:
                self.col = min(3, self.col * 4 // 10)
            elif special_old and not special_new:
                self.col = min(9, self.col * 10 // 4 + 1)
        elif action in (LEFT, RIGHT):
            width = 4 if self.row == len(self.ROWS) else 10
            self.col = (self.col + (-1 if action == LEFT else 1)) % width
        elif action == A:
            k = self._key(self.row, self.col)
            if k == "SPACE":
                self._type(" ")
            elif k == "DEL":
                self.value = self.value[:-1]
            elif k == "CAPS":
                self.caps = not self.caps
            elif k == "DONE":
                self._finish()
            else:
                self._type(k)
        elif action == X:
            self.value = self.value[:-1]
        elif action == Y:
            self.caps = not self.caps
        elif action == START:
            self._finish()
        elif action == B:
            self.app.pop()
            if self.on_cancel:
                self.on_cancel()

    def draw(self, ui):
        who = "" if self.owner is None else "  (%s)" % self.app.pads.label(self.owner)
        ui.title(self.heading.upper() + who, "A type   X delete   Y caps   START done   B cancel")
        w = ui.surface.get_width()
        s = ui.s
        field = ui.box((w / 2 - 420 * s, 180 * s, 840 * s, 90 * s), PANEL, ACCENT)
        shown = self.value + ("_" if int(time.monotonic() * 2) % 2 == 0 else " ")
        ui.text(shown, field.center, 48, anchor="center")
        ui.text("%d / %d" % (len(self.value), MAX_NAME), (field.right, field.bottom + 8 * s), 24,
                MUTED, anchor="topright")
        key, gap = 92 * s, 10 * s
        left = w / 2 - (10 * key + 9 * gap) / 2
        top = 320 * s
        for r, row in enumerate(self.ROWS):
            for c in range(len(row)):
                sel = (r, c) == (self.row, self.col)
                rect = ui.box((left + c * (key + gap), top + r * (key + gap), key, key),
                              PANEL_HI if sel else PANEL, ACCENT if sel else None)
                ui.text(self._key(r, c), rect.center, 40, bold=sel, anchor="center")
        r = len(self.ROWS)
        wide = (10 * key + 9 * gap - 3 * gap) / 4
        for c, label in enumerate(self.SPECIAL):
            sel = (r, c) == (self.row, self.col)
            txt = label if label != "CAPS" else ("caps: ON" if self.caps else "caps: off")
            rect = ui.box((left + c * (wide + gap), top + r * (key + gap), wide, key),
                          PANEL_HI if sel else PANEL, ACCENT if sel else None)
            ui.text(txt, rect.center, 32, bold=sel, anchor="center")
        if self.error:
            ui.text(self.error, (w / 2, top + 5 * (key + gap) + 20 * s), 30, ACCENT, anchor="midtop")


class Slot:
    def __init__(self, pad, colour):
        self.pad = pad
        self.colour = colour
        self.choice = 0          # index into profile choices
        self.profile = None      # locked profile name
        self.hwnd = None
        self.proc = None
        self.quarter = None      # index into app.quarters
        self.new_name = ""       # suggested name for "+ New profile" (from Pad Hub)


class Lobby(Screen):
    def __init__(self, app):
        super().__init__(app)
        self.slots = []
        self.flash = ""
        self.flash_until = 0

    def slot_for(self, pad):
        for s in self.slots:
            if s.pad == pad:
                return s
        return None

    def choices(self):
        return self.app.profiles.names + ["+ New profile"]

    def taken(self, name, me):
        return any(s is not me and s.profile == name for s in self.slots)

    def say(self, msg):
        self.flash, self.flash_until = msg, time.monotonic() + 2.5

    def free_colour(self):
        used = {s.colour for s in self.slots}
        return next(c for c in PLAYER_COLOURS if c not in used)

    def on_pad_removed(self, pad):
        s = self.slot_for(pad)
        if s:
            self.slots.remove(s)

    def suggest(self, slot):
        """Starts the pad on the profile its owner uses in other games, if Pad Hub knows it."""
        names = self.app.profiles.names
        lower = [n.lower() for n in names]
        for cand in self.app.hub.suggested_profiles(self.app.pads.ids.get(slot.pad, {})):
            cand = (cand or "").strip()[:MAX_NAME]
            if not cand:
                continue
            if cand.lower() in lower:
                i = lower.index(cand.lower())
                if not self.taken(names[i], slot):
                    slot.choice = i
                    return
            elif not slot.new_name:
                slot.new_name = cand
        if slot.new_name:
            slot.choice = len(names)   # "+ New profile", typed for them already

    def on_action(self, pad, action):
        slot = self.slot_for(pad)
        if slot is None:
            if action == A:
                if len(self.slots) >= self.app.player_cap():
                    self.say("Lobby is full (%d players)" % self.app.player_cap())
                else:
                    s = Slot(pad, self.free_colour())
                    names = self.app.profiles.names
                    free = [i for i, n in enumerate(names) if not self.taken(n, s)]
                    s.choice = free[0] if free else len(names)
                    self.suggest(s)
                    self.slots.append(s)
            elif action == B and not self.slots:
                self.app.pop()
            return
        choices = self.choices()
        if slot.profile is None:
            if action in (UP, LEFT):
                slot.choice = (slot.choice - 1) % len(choices)
            elif action in (DOWN, RIGHT):
                slot.choice = (slot.choice + 1) % len(choices)
            elif action == A:
                pick = choices[slot.choice]
                if pick == "+ New profile":
                    def done(name, s=slot):
                        self.app.profiles.add(name)
                        s.profile = name
                        s.choice = self.app.profiles.names.index(name)
                    self.app.push(Keyboard(self.app, pad, "New profile", slot.new_name, done))
                elif self.taken(pick, slot):
                    self.say("%s is already picked" % pick)
                else:
                    slot.profile = pick
            elif action == B:
                self.slots.remove(slot)
        else:
            if action == B:
                slot.profile = None
            elif action == START:
                self.try_start()

    def try_start(self):
        if not self.slots:
            return
        if any(s.profile is None for s in self.slots):
            self.say("Everyone needs to pick a profile first")
            return
        self.app.start_session(self.slots)

    def draw(self, ui):
        ui.title("LOBBY", "A join / pick   B back   START launch when everyone is ready")
        w, h = ui.surface.get_size()
        s = ui.s
        cap = self.app.player_cap()
        cols = 4
        pw, ph, gap = 400 * s, 300 * s, 24 * s
        left = (w - (cols * pw + (cols - 1) * gap)) / 2
        top = 190 * s
        choices = self.choices()
        for i in range(cap):
            x = left + (i % cols) * (pw + gap)
            y = top + (i // cols) * (ph + gap)
            if i < len(self.slots):
                slot = self.slots[i]
                ui.box((x, y, pw, ph), PANEL, slot.colour, 4)
                ui.text("PLAYER %d" % (i + 1), (x + 24 * s, y + 20 * s), 30, slot.colour, True)
                ui.text(self.app.pad_label(slot.pad), (x + pw - 24 * s, y + 24 * s), 24, MUTED,
                        anchor="topright")
                if slot.profile:
                    ui.text(slot.profile, (x + pw / 2, y + ph / 2 - 10 * s), 40, bold=True,
                            anchor="center")
                    ui.text("READY", (x + pw / 2, y + ph - 50 * s), 30, (76, 175, 80), True,
                            anchor="center")
                else:
                    pick = choices[slot.choice % len(choices)]
                    if pick == "+ New profile" and slot.new_name:
                        pick = "+ New: %s" % slot.new_name
                    taken = pick != "+ New profile" and self.taken(pick, slot)
                    ui.text("<  %s  >" % pick, (x + pw / 2, y + ph / 2 - 10 * s), 36,
                            MUTED if taken else TEXT, anchor="center")
                    ui.text("A to choose", (x + pw / 2, y + ph - 50 * s), 26, MUTED, anchor="center")
            else:
                ui.box((x, y, pw, ph), (20, 24, 30), PANEL_HI, 2)
                ui.text("Press A to join", (x + pw / 2, y + ph / 2), 30, MUTED, anchor="center")
        if len(self.app.monitors) == 1 and self.app.cfg["max_players"] > 4:
            ui.text("Connect a second TV (extended desktop) for players 5 to 8",
                    (w / 2, top + 2 * (ph + gap) + 10 * s), 26, MUTED, anchor="midtop")
        if self.flash and time.monotonic() < self.flash_until:
            ui.text(self.flash, (w / 2, 150 * s), 30, ACCENT, anchor="center")


class Session(Screen):
    """Starts one game copy per player, tiles the windows, then waits in the background."""

    def __init__(self, app, slots):
        super().__init__(app)
        self.slots = slots
        self.status = "Starting..."
        self.error = ""
        self.next_launch = 0
        self.launched = 0
        self.started_at = time.monotonic()
        self.hidden = False
        self.replace_until = {}
        self.next_focus_refresh = 0

    def command_for(self, i, slot):
        cfg = self.app.cfg
        q = self.app.quarters[slot.quarter]
        boot = os.path.expandvars(cfg["bootstrapper"])
        fields = {"name": slot.profile, "width": q[2], "height": q[3], "player": i + 1}
        args = [a.format(**fields) for a in cfg["game_args"]]
        extra = cfg["host_extra_args"] if i == 0 else cfg["guest_extra_args"]
        args += [a.format(**fields) for a in extra]
        if i == 0 and cfg.get("pass_couch_order", True):
            # Player order for the couch_teams script mod: one team per TV.
            order = ",".join(s.profile.replace(",", "") for s in self.slots)
            args += ["+set", "couch_order", order]
        return [boot, cfg["game_mode"], cfg["game_folder"]] + args

    def update(self):
        now = time.monotonic()
        if self.error:
            return
        if self.launched == 0:
            problem = game_folder_problem(self.app.cfg.get("game_folder", ""))
            if problem:
                self.error = problem + "\nGo back and choose Game folder on the main menu."
                return
        if self.launched < len(self.slots) and now >= self.next_launch:
            slot = self.slots[self.launched]
            cmd = self.command_for(self.launched, slot)
            if self.launched == 0 and self.app.cfg["route_controllers"]:
                problem = install_proxy(self.app.cfg)
                if problem:
                    self.error = problem
                    return
            env = dict(os.environ)
            if self.app.cfg["route_controllers"]:
                env["BO2SPLIT_SLOT"] = str(self.launched + 1)
                env["BO2SPLIT_FAKEFOCUS"] = "1" if self.app.cfg["fake_focus"] else "0"
            # Plutonium must run from its own folder (the one holding bin\ and storage\);
            # started from the game folder it fails with "Unable to load binary into memory".
            plutonium_root = os.path.dirname(os.path.dirname(os.path.abspath(cmd[0])))
            extra = {}
            if winapi.IS_WINDOWS:
                extra["creationflags"] = 0x08000000   # CREATE_NO_WINDOW: no console per copy
                extra["stdout"] = subprocess.DEVNULL
                extra["stderr"] = subprocess.DEVNULL
                extra["stdin"] = subprocess.DEVNULL
            try:
                slot.proc = subprocess.Popen(cmd, cwd=plutonium_root, env=env, **extra)
            except OSError as e:
                self.error = "Could not start the game: %s\n%s\nCheck %s" % (e, cmd[0], CONFIG_PATH)
                return
            self.launched += 1
            self.status = "Started player %d of %d" % (self.launched, len(self.slots))
            self.next_launch = now + self.app.cfg["seconds_between_launches"]
        for slot in self.slots[:self.launched]:
            if slot.hwnd is None and slot.proc is not None:
                slot.hwnd = winapi.find_main_window(slot.proc.pid)
                if slot.hwnd:
                    self.replace_until[id(slot)] = now + 30
            if slot.hwnd and now < self.replace_until.get(id(slot), 0):
                # the game may resize itself while it loads, so keep putting it back for a while
                winapi.place_borderless(slot.hwnd, self.app.quarters[slot.quarter])
        if self.app.cfg.get("fake_focus", True) and now >= self.next_focus_refresh:
            # BO2 can stop reading pads after a background window loses activation. Reassert
            # activation for every copy; the proxy also intercepts subsequent deactivate events.
            for slot in self.slots[:self.launched]:
                if slot.hwnd:
                    winapi.force_active(slot.hwnd)
            self.next_focus_refresh = now + 0.5
        all_up = self.launched == len(self.slots) and all(s.hwnd for s in self.slots)
        waited = now - self.started_at > self.app.cfg["seconds_to_wait_for_window"]
        if all_up and not self.hidden:
            self.status = "All players are in. Hold Back + Start on any controller to pick screen areas."
            self.app.hide_launcher()
            self.hidden = True
        elif not all_up and waited and not self.hidden and winapi.IS_WINDOWS:
            self.status = "Some game windows did not appear. Hold Back + Start to pick screen areas anyway."
        if self.launched == len(self.slots) and all(
                s.proc is not None and s.proc.poll() is not None for s in self.slots):
            self.app.end_session("All game copies have closed.")

    def on_action(self, pad, action):
        if self.error and action in (A, B):
            self.app.end_session(None)

    def draw(self, ui):
        ui.title("STARTING GAME", "Hold Back + Start on any controller during the game lobby to pick screen areas")
        w = ui.surface.get_width()
        s = ui.s
        if self.error:
            for i, line in enumerate(self.error.split("\n")):
                ui.text(line, (w / 2, 260 * s + i * 44 * s), 28, ACCENT, anchor="midtop")
            ui.text("Press A to go back", (w / 2, 450 * s), 28, MUTED, anchor="midtop")
            return
        ui.text(self.status, (w / 2, 220 * s), 32, anchor="midtop")
        for i, slot in enumerate(self.slots):
            state = "window ready" if slot.hwnd else ("starting" if slot.proc else "waiting")
            ui.text("Player %d  %s  -  %s" % (i + 1, slot.profile, state),
                    (w / 2, 320 * s + i * 52 * s), 30, slot.colour, anchor="midtop")


class QuarterPicker(Screen):
    """Overlay across every TV. Each player moves to a quarter and presses A to claim it."""

    def __init__(self, app, slots, on_close):
        super().__init__(app)
        self.slots = slots
        self.on_close = on_close
        self.cursor = {id(s): s.quarter for s in slots}
        self.claimed = {}
        self.done_at = None

    def slot_for(self, pad):
        return next((s for s in self.slots if s.pad == pad), None)

    def owner_of(self, q):
        return next((sid for sid, cq in self.claimed.items() if cq == q), None)

    def move(self, slot, action):
        cur = self.app.quarters[self.cursor[id(slot)]]
        cx, cy = cur[0] + cur[2] / 2, cur[1] + cur[3] / 2
        best, best_score = None, None
        for i, q in enumerate(self.app.quarters):
            qx, qy = q[0] + q[2] / 2, q[1] + q[3] / 2
            dx, dy = qx - cx, qy - cy
            along = {RIGHT: dx, LEFT: -dx, DOWN: dy, UP: -dy}[action]
            across = abs(dy) if action in (LEFT, RIGHT) else abs(dx)
            if along <= 0:
                continue
            score = along + 2 * across
            if best_score is None or score < best_score:
                best, best_score = i, score
        if best is not None:
            self.cursor[id(slot)] = best

    def on_action(self, pad, action):
        slot = self.slot_for(pad)
        if slot is None or self.done_at:
            return
        sid = id(slot)
        if action in (UP, DOWN, LEFT, RIGHT) and sid not in self.claimed:
            self.move(slot, action)
        elif action == A and sid not in self.claimed:
            q = self.cursor[sid]
            if self.owner_of(q) is None:
                self.claimed[sid] = q
                if len(self.claimed) == len(self.slots):
                    self.done_at = time.monotonic() + 0.8
        elif action == B:
            self.claimed.pop(sid, None)
        elif action == START:
            self.on_close(None)   # keep the current layout

    def update(self):
        if self.done_at and time.monotonic() >= self.done_at:
            self.on_close({id(s): self.claimed[id(s)] for s in self.slots})

    def draw(self, ui):
        surf = ui.surface
        surf.fill((0, 0, 0))
        vx, vy, _, _ = self.app.virtual
        s = ui.s
        for i, q in enumerate(self.app.quarters):
            r = pygame.Rect(q[0] - vx + 6, q[1] - vy + 6, q[2] - 12, q[3] - 12)
            owner = self.owner_of(i)
            slot = next((sl for sl in self.slots if id(sl) == owner), None)
            here = [sl for sl in self.slots if self.cursor[id(sl)] == i and id(sl) not in self.claimed]
            if slot:
                ui.box(r, tuple(c // 3 for c in slot.colour), slot.colour, 8)
                ui.text(slot.profile, r.center, 72, bold=True, anchor="center")
                ui.text("PLAYER %d" % (self.slots.index(slot) + 1), (r.centerx, r.centery + 70 * s),
                        36, slot.colour, True, anchor="center")
            else:
                ui.box(r, (22, 26, 32), here[0].colour if here else PANEL_HI, 8 if here else 2)
                for k, sl in enumerate(here):
                    ui.text("P%d  %s" % (self.slots.index(sl) + 1, sl.profile),
                            (r.centerx, r.centery - 40 * s + k * 50 * s), 40, sl.colour, True,
                            anchor="center")
                if not here:
                    ui.text("free", r.center, 36, MUTED, anchor="center")
        m = self.app.monitors[0]
        hint = ("All set!" if self.done_at else
                "Move to a quarter, A to claim, B to change.  START keeps the current layout.")
        img = ui.font(30, True).render(hint, True, ACCENT)
        rect = img.get_rect(midtop=(int(m[0] - vx + m[2] / 2), int(m[1] - vy + m[3] / 2 - img.get_height() / 2)))
        ui.box(rect.inflate(40 * s, 24 * s), (0, 0, 0), ACCENT, 2)
        surf.blit(img, rect)


# --------------------------------------------------------------------------- app

class App:
    def __init__(self):
        pygame.init()
        self.cfg = load_config()
        self.updater = GitHubUpdater(self)
        self.profiles = Profiles()
        self.pads = Pads()
        self.bridge = PadBridge(self.pads)
        self.hub = PadHub(PAD_HUB_APP, self.cfg.get("pad_hub_port", PAD_HUB_PORT),
                          enabled=bool(self.cfg.get("pad_hub", True)))
        self.lit = {}            # pad -> light bar colour it had before the launcher set it
        self.monitors = winapi.monitors()
        self.virtual = winapi.virtual_screen()
        self.quarters = self.make_quarters()
        self.stack = []
        self.running = True
        self.message = ""
        self.session = None
        self.picker = None
        pygame.display.set_caption(APP_NAME)
        self.open_launcher_window()
        self.ui = UI(self.screen)
        self.push(MainMenu(self))

    # layout -----------------------------------------------------------------
    def make_quarters(self):
        out = []
        for (x, y, w, h) in self.monitors:
            hw, hh = w // 2, h // 2
            out += [(x, y, hw, hh), (x + hw, y, w - hw, hh),
                    (x, y + hh, hw, h - hh), (x + hw, y + hh, w - hw, h - hh)]
        return out

    def player_cap(self):
        return max(1, min(int(self.cfg["max_players"]), 8, len(self.quarters)))

    def hwnd(self):
        try:
            return pygame.display.get_wm_info().get("window")
        except pygame.error:
            return None

    def open_launcher_window(self):
        if self.cfg.get("launcher_windowed") or not winapi.IS_WINDOWS:
            self.screen = pygame.display.set_mode((1280, 720))
            return
        m = self.monitors[0]
        self.screen = pygame.display.set_mode((m[2], m[3]), pygame.NOFRAME)
        winapi.show_topmost(self.hwnd(), m)
        winapi.user32.SetWindowPos(self.hwnd(), winapi.HWND_NOTOPMOST, m[0], m[1], m[2], m[3], 0)

    def open_overlay_window(self):
        vx, vy, vw, vh = self.virtual
        if winapi.IS_WINDOWS:
            self.screen = pygame.display.set_mode((vw, vh), pygame.NOFRAME)
            winapi.show_topmost(self.hwnd(), self.virtual)
        else:
            self.screen = pygame.display.set_mode((vw, vh))
        self.ui.set_surface(self.screen)

    def hide_launcher(self):
        winapi.hide(self.hwnd())

    # Pad Hub ----------------------------------------------------------------
    def draw_hub_status(self):
        if not self.hub.enabled:
            label, colour = "PAD HUB: OFF", MUTED
        elif self.hub.connected:
            label, colour = "PAD HUB: CONNECTED", (76, 175, 80)
        else:
            label, colour = "PAD HUB: NOT CONNECTED", ACCENT
        self.ui.text(label, (self.ui.surface.get_width() - 24 * self.ui.s, 22 * self.ui.s),
                     22, colour, True, anchor="topright")

    def pad_label(self, pad):
        label = self.pads.label(pad)
        kind = self.hub.pad_label(self.pads.ids.get(pad, {})) if self.hub.connected else None
        return "%s (%s)" % (label, kind) if kind else label

    def current_slots(self):
        if self.session:
            return self.session.slots
        lobby = next((scr for scr in self.stack if isinstance(scr, Lobby)), None)
        return lobby.slots if lobby else []

    def sync_hub(self):
        """Tells Pad Hub who is playing, on which pad, as whom. Only sends what changed."""
        hub = self.hub
        if not hub.enabled:
            return
        hub.set_profiles(self.profiles.names)
        slots = self.current_slots()
        teams = len(slots) > 4 and self.cfg.get("pass_couch_order", True)
        entries = []
        for i, slot in enumerate(slots):
            match = self.pads.ids.get(slot.pad)
            if not match:      # keyboard, or a pad SDL gave no path for
                continue
            e = dict(match)
            e.update(player=i + 1, color=list(slot.colour), ready=slot.profile is not None)
            if slot.profile:
                e["profile"] = slot.profile
            if teams:
                e["team"] = "TV 1" if i < 4 else "TV 2"
            entries.append(e)
        hub.set_lobby(entries)
        hub.set_menu(1 if self.session and slots else None)   # player 1 sets up the private match
        if not hub.connected:
            self.lit.clear()   # the hub keeps its own colours when it restarts
            return
        if not self.cfg.get("pad_hub_light_bars", True):
            return
        in_use = {slot.pad: slot for slot in slots}
        for pad, slot in in_use.items():
            match = self.pads.ids.get(pad)
            if pad in self.lit or not match:
                continue
            known, old = hub.pad_led(match)
            if known:
                self.lit[pad] = old
                hub.led(match, slot.colour)
        for pad in [p for p in self.lit if p not in in_use]:
            self.restore_light(pad)

    def restore_light(self, pad):
        old = self.lit.pop(pad)
        match = self.pads.ids.get(pad)
        if match and self.hub.connected:
            self.hub.led(match, old)

    def close_hub(self):
        for pad in list(self.lit):
            self.restore_light(pad)
        self.hub.send({"cmd": "lobby", "pads": []})
        self.hub.close()

    # screens ----------------------------------------------------------------
    def push(self, screen):
        self.stack.append(screen)

    def pop(self):
        if len(self.stack) > 1:
            self.stack.pop()

    def top(self):
        return self.stack[-1]

    def start_session(self, slots):
        for i, s in enumerate(slots):
            s.quarter = i
        self.session = Session(self, slots)
        self.stack = [self.stack[0], self.session]

    def end_session(self, message):
        self.bridge.clear()
        self.session = None
        self.picker = None
        self.message = message or ""
        self.stack = [MainMenu(self)]
        self.open_launcher_window()
        self.ui.set_surface(self.screen)

    def open_picker(self):
        slots = self.session.slots
        self.picker = QuarterPicker(self, slots, self.close_picker)
        self.open_overlay_window()

    def close_picker(self, result):
        if result:
            for slot in self.session.slots:
                slot.quarter = result[id(slot)]
                winapi.place_borderless(slot.hwnd, self.quarters[slot.quarter])
        self.picker = None
        self.pads.clear_combo()
        self.hide_launcher()

    # loop -------------------------------------------------------------------
    def run(self):
        clock = pygame.time.Clock()
        while self.running:
            events = pygame.event.get()
            for e in events:
                if e.type == pygame.QUIT:
                    self.running = False
            actions, removed = self.pads.handle(events)
            for pad in removed:
                for scr in self.stack:
                    scr.on_pad_removed(pad)
            active = self.picker or self.top()
            for pad, action in actions:
                active.on_action(pad, action)
                active = self.picker or self.top()
            if self.session and self.session.hidden and not self.picker:
                pad = self.pads.combo_held(self.cfg["back_hold_seconds"])
                if pad is not None and any(s.pad == pad for s in self.session.slots):
                    self.pads.clear_combo()
                    self.open_picker()
            if self.session:
                self.bridge.update(self.session.slots, frozen=self.picker is not None)
            if self.picker:
                self.picker.update()
            self.sync_hub()
            for scr in list(self.stack):
                if scr is self.session or scr is self.top():
                    scr.update()
            if self.picker:
                self.picker.draw(self.ui)
            elif not (self.session and self.session.hidden):
                self.screen.fill(BG)
                self.top().draw(self.ui)
            self.draw_hub_status()
            pygame.display.flip()
            clock.tick(250 if self.session else 60)   # fast while game copies read the pads
        self.close_hub()
        pygame.quit()


def main():
    try:
        App().run()
    except Exception:
        import traceback
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(os.path.join(DATA_DIR, "crash.log"), "w", encoding="utf-8") as f:
            traceback.print_exc(file=f)
        raise


if __name__ == "__main__":
    main()
