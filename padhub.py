"""Pad Hub client for the BO2 Split Launcher.

Pad Hub (github.com/T3chnobone/Pad-Hub) is a tray app that owns the controllers and shares
lobby, profile and light bar information between games over a localhost JSON protocol:
TCP 127.0.0.1:27935, one JSON object per line both ways.

The launcher uses it to:
- publish its lobby (which pad is which player, profile and team), so the hub window and
  other games show who is playing as who;
- light each PS4/PS5 pad's light bar in that player's lobby colour, and put the old colour back
  when the session ends;
- offer its profile names on the hub's People page;
- read the People page and other games' lobbies, so a pad that joins starts on the profile
  its owner already uses (for example GoldenEye's "Bond" linked to "Anthony" here).

Nothing waits on the hub: it is reached from a background thread, retried every 2 seconds,
and every call here is a no-op while it is not running.
"""
import ctypes
import json
import os
import socket
import sys
import threading
import time

DEFAULT_PORT = 27935
RETRY_SECONDS = 2.0


# --------------------------------------------------------------------------- pad identity

class SdlIds:
    """Reads the SDL device path and serial of an open controller, the same values Pad Hub uses
    to tell pads apart (SDL_GameControllerPath / SDL_GameControllerGetSerial).

    pygame does not expose them, so they are read from the SDL2 library pygame has already loaded.
    """

    def __init__(self):
        self.lib = None
        try:
            self.lib = self._load()
        except Exception:
            self.lib = None
        if self.lib is None:
            return
        for name, args, res in (("SDL_JoystickFromInstanceID", [ctypes.c_int32], ctypes.c_void_p),
                                ("SDL_JoystickPath", [ctypes.c_void_p], ctypes.c_char_p),
                                ("SDL_JoystickGetSerial", [ctypes.c_void_p], ctypes.c_char_p)):
            fn = getattr(self.lib, name, None)
            if fn is not None:
                fn.argtypes, fn.restype = args, res

    @staticmethod
    def _load():
        if sys.platform == "win32":
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetModuleHandleW.restype = ctypes.c_void_p
            k32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
            h = k32.GetModuleHandleW("SDL2.dll")
            return ctypes.CDLL("SDL2.dll", handle=h) if h else None
        # Linux / macOS: find the libSDL2 that pygame mapped into this process
        try:
            with open("/proc/self/maps", "r") as f:
                for line in f:
                    path = line.strip().split(" ")[-1]
                    if "libSDL2-2.0" in os.path.basename(path) or os.path.basename(path).startswith("libSDL2-"):
                        return ctypes.CDLL(path)
        except OSError:
            pass
        return None

    def ids(self, instance_id):
        """{'path': ..., 'serial': ...} for an open controller; empty values are left out."""
        out = {}
        if self.lib is None:
            return out
        try:
            joy = self.lib.SDL_JoystickFromInstanceID(int(instance_id))
            if not joy:
                return out
            for key, name in (("path", "SDL_JoystickPath"), ("serial", "SDL_JoystickGetSerial")):
                fn = getattr(self.lib, name, None)
                if fn is None:
                    continue
                v = fn(joy)
                if v:
                    out[key] = v.decode("utf-8", "replace")
        except Exception:
            pass
        return out


# --------------------------------------------------------------------------- client

class PadHub:
    def __init__(self, app_name, port=DEFAULT_PORT, enabled=True, log=None):
        self.app_name = app_name
        self.port = int(port)
        self.enabled = enabled
        self.log = log or (lambda msg: None)
        self.lock = threading.Lock()
        self.sock = None
        self.connected = False
        self.state = {}
        self.changed = False
        # what this app has published, sent again when the hub (re)connects
        self.published = {}          # cmd -> message
        self.running = True
        if enabled:
            threading.Thread(target=self._run, name="padhub", daemon=True).start()

    # ---- connection thread ------------------------------------------------
    def _run(self):
        while self.running:
            try:
                s = socket.create_connection(("127.0.0.1", self.port), timeout=1.0)
            except OSError:
                time.sleep(RETRY_SECONDS)
                continue
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.settimeout(None)
                with self.lock:
                    self.sock = s
                    self._send_locked({"cmd": "hello", "app": self.app_name})
                    for msg in self.published.values():
                        self._send_locked(msg)
                    self.connected = True
                self.log("Pad Hub connected on port %d" % self.port)
                f = s.makefile("rb")
                for line in f:
                    try:
                        msg = json.loads(line.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    if isinstance(msg, dict) and msg.get("type") == "state":
                        with self.lock:
                            self.state = msg
                            self.changed = True
                    elif isinstance(msg, dict) and msg.get("type") == "error":
                        self.log("Pad Hub: %s" % msg.get("message"))
            except OSError:
                pass
            with self.lock:
                self.sock = None
                self.connected = False
                self.state = {}
                self.changed = True
            try:
                s.close()
            except OSError:
                pass
            self.log("Pad Hub disconnected")
            time.sleep(RETRY_SECONDS)

    def _send_locked(self, msg):
        if self.sock is None:
            return
        try:
            self.sock.sendall((json.dumps(msg) + "\n").encode("utf-8"))
        except OSError:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def send(self, msg):
        if not self.enabled:
            return
        with self.lock:
            self._send_locked(msg)

    def publish(self, key, msg):
        """Sends msg if it differs from what was last published under key, and remembers it
        so it is sent again after the hub restarts."""
        if not self.enabled:
            return
        with self.lock:
            if self.published.get(key) == msg:
                return
            self.published[key] = msg
            self._send_locked(msg)

    def close(self):
        self.running = False
        with self.lock:
            if self.sock is not None:
                try:
                    self.sock.close()
                except OSError:
                    pass
                self.sock = None

    # ---- publishing -------------------------------------------------------
    def set_profiles(self, names):
        self.publish("profiles", {"cmd": "profiles", "names": list(names)})

    def set_lobby(self, entries):
        """entries: list of dicts with pad match fields (path/serial) plus player, profile, team..."""
        self.publish("lobby", {"cmd": "lobby", "pads": entries})

    def set_menu(self, player):
        """Who controls the menus. None clears it, but only if this app was the one that set it,
        so another game's menu owner is left alone."""
        if player:
            self.publish("menu", {"cmd": "menu", "player": player})
            return
        with self.lock:
            if self.published.pop("menu", None) is not None:
                self._send_locked({"cmd": "menu"})

    def led(self, match, rgb):
        """Temporary light bar colour (not saved in the hub). rgb None = hub/SDL default."""
        msg = {"cmd": "led", "rgb": list(rgb) if rgb is not None else None}
        msg.update(match)
        self.send(msg)

    # ---- reading ----------------------------------------------------------
    def snapshot(self):
        with self.lock:
            return self.state

    def state_changed(self):
        with self.lock:
            c, self.changed = self.changed, False
            return c

    @staticmethod
    def _same(a, b):
        return bool(a) and bool(b) and a.lower() == b.lower()

    def hub_pad(self, match, state=None):
        """The hub's entry for one of our pads (matched by path, then serial), or None."""
        state = state if state is not None else self.snapshot()
        pads = state.get("pads") or []
        for key in ("path", "serial"):
            want = match.get(key)
            if want:
                for p in pads:
                    if self._same(p.get(key), want):
                        return p
        return None

    def suggested_profiles(self, match):
        """Names this pad's owner may use here, best first, judging by the People page and other
        games' lobbies: the profile linked to this app, the person's name, the other game's profile."""
        state = self.snapshot()
        hp = self.hub_pad(match, state)
        if hp is None:
            return []
        people = {p.get("name"): (p.get("profiles") or {}) for p in state.get("people") or []}
        out = []
        for e in state.get("lobby") or []:
            if e.get("pad") != hp.get("pad") or e.get("app") == self.app_name:
                continue
            person = e.get("person")
            if person and people.get(person, {}).get(self.app_name):
                out.append(people[person][self.app_name])
            if person:
                out.append(person)
            if e.get("profile"):
                out.append(e["profile"])
        return out

    def pad_label(self, match):
        """Short description of the pad from the hub, e.g. 'PS5', or None."""
        hp = self.hub_pad(match)
        return hp.get("type_name") if hp else None

    def pad_led(self, match):
        """(known, rgb or None): the light bar colour the hub has for this pad right now."""
        hp = self.hub_pad(match)
        if hp is None or not hp.get("has_led"):
            return False, None
        return True, hp.get("led")
