"""
VPN TOOL v2 - one command to get on the VPN *and* keep the internet working.

  1. Connects Ivanti Secure Access (Connect -> Proceed -> TOTP token) if it isn't up yet
  2. Adds split-tunnel routes so public internet goes out over Wi-Fi
  3. Checks that the internet really goes the right way

Usage:
  vpn                 connect (if needed) + routes, then offer to keep watching   [admin]
                      (opens the terminal view or the app - whichever you chose)
  vpn app             the window + tray app (VPNTool.exe opens this directly)     [admin]
  vpn terminal        connect in the terminal view, whatever you chose            [admin]
  vpn style app|terminal   choose what `vpn` opens
  vpn watch           connect + routes, then watch and auto-reconnect             [admin]
  vpn routes          routes only, don't touch Ivanti                             [admin]
  vpn off             remove the routes again                                     [admin]
  vpn setup           save the TOTP secret (Windows Credential Manager)
  vpn profile         choose which Ivanti connection to use (several profiles)
  vpn install         create the Win+R launchers: vpn, vpnoff  (run once per user)
  vpn update          update to the latest version from GitHub
  vpn inspect         dump the Ivanti window controls (debugging)
  vpn help            show this list

First time on a new laptop:  python vpn.py install   then press Win+R and type  vpn

Requires:  pywinauto pyotp keyring (installed automatically on first run)
"""
import contextlib
import ctypes
import getpass
import importlib.util
import json
import ipaddress
import os
import random
import shutil
import re
import socket
import subprocess
import sys
import threading
from collections import deque
import time
import warnings
from ctypes import wintypes

try:
    import msvcrt
except ImportError:          # not Windows
    msvcrt = None

TOOL_VERSION = "20261212.8"
TOOL_AUTHOR = "github.com/Ma7amed/ivanti-vpn-tool"
TOOL_DESCRIPTION = "Connect Ivanti VPN and keep internet access while it runs"

def ver_key(v: str):
    """'20261212' -> (20261212, 0), '20261212.2' -> (20261212, 2): sortable versions."""
    m = re.match(r"\s*v?(\d+)(?:\.(\d+))?", str(v or ""))
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


# --- updates from GitHub
UPDATE_REPO = "Ma7amed/ivanti-vpn-tool"     # owner/repo on GitHub
UPDATE_BRANCH = "main"
UPDATE_CHECK_HOURS = 24     # normal runs check for a newer version at most this often (0 = never)

# =============================================================== settings ===
FINAL_DELAY_SECONDS = 4     # result stays on screen this long (any key keeps it open)
COUNTDOWN_SECONDS = 3
PREFER_WINDOWS_TERMINAL = True  # reopen in Windows Terminal when Windows gave us the old console
WATCH_PROMPT_SECONDS = 10   # "keep watching?" question at the end; no answer = close
WATCH_INTERVAL = 10         # seconds between checks while watching
# Account-lockout protection while watching:
WATCH_BACKOFF = [60, 120, 300, 600, 900]  # wait before retry #1, #2, ... (seconds)
WATCH_MAX_FAILS = 5         # stop watching after this many failed reconnects in a row
WATCH_MAX_TOKEN_FAILS = 2   # stop watching after this many failed logins *with a token* per hour
WATCH_TOKEN_TRIES = 1       # codes per automatic reconnect (manual runs use MAX_TOKEN_TRIES)       # auto-pick the Wi-Fi interface after this many seconds

# --- Ivanti
PULSE_EXE_CANDIDATES = [
    r"C:\Program Files (x86)\Common Files\Pulse Secure\JamUI\Pulse.exe",
    r"C:\Program Files (x86)\Pulse Secure\Pulse\Pulse.exe",
]
KEYRING_SERVICE = "pulse_autologin"
ADAPTER_MATCH = r"Juniper|Pulse|Ivanti"   # Ivanti tunnel adapter (gone when disconnected)
CONNECT_TIMEOUT = 300       # seconds; connecting can be slow
VPN_SETTLE_SECONDS = 5      # let Ivanti finish its own routes before we add ours
MINIMIZE_IVANTI = True      # minimize the Ivanti window once connected
IVANTI_UI = "auto"          # "auto" (detect), "classic" or "newux" - Ivanti's UI mode
NEWUX_RESUBMIT_AFTER = 15   # New-UX token panel still there this long after sending -> treat as re-prompt
FOCUS_GUARD = True          # while connecting: instantly hand the keyboard back if Ivanti grabs it
SHOW_IVANTI_AFTER = 5       # Ivanti already running: wait this long for its own windows before
                            # opening the main window ourselves
IVANTI_IN_BACKGROUND = True # give the keyboard back to your app when Ivanti pops a window up
                            # (the window stays visible, just not focused); False = leave it
TOTP_MIN_LEFT = 5           # don't send a code that expires in < N seconds
MAX_TOKEN_TRIES = 2
MISSING_BOX_GRACE = 6       # token window with no token box for this long -> restart Ivanti
NO_WINDOW_GRACE = 30        # no Ivanti window at all for this long -> restart Ivanti
MAX_RESTARTS = 2            # give up after restarting Ivanti this many times
STALL_SECONDS = 90          # Ivanti "Connecting" with no progress this long -> restart it
PULSE_SERVICE = "PulseSecureService"   # background service the Ivanti UI talks to
PROFILE_COUNTDOWN = 3       # seconds to re-choose the saved Ivanti connection
CONNSTORE_CANDIDATES = [     # where Ivanti keeps its connection list
    r"C:\ProgramData\Pulse Secure\ConnectionStore\connstore.dat",
    r"C:\ProgramData\Ivanti Secure Access\ConnectionStore\connstore.dat",
]
SETTINGS_FILE = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "VPNTool", "vpn_settings.json")
FROZEN = getattr(sys, "frozen", False)          # True when running as a built .exe
CLI_ASSET, APP_ASSET = "vpn.exe", "VPNTool.exe"  # release file names
APP_BUILD = FROZEN and os.path.basename(sys.executable).lower() == APP_ASSET.lower()  # the app exe
PACKAGES = {"pywinauto": "pywinauto", "pyotp": "pyotp", "keyring": "keyring",   # module -> pip name
            "pystray": "pystray", "PIL": "pillow"}
PIP_EXTRA_ARGS = []         # e.g. ["--proxy", "http://proxy.company.com:8080"]
ON_EXISTING_SESSION = "replace"   # "Session already running" window: "replace" = Connect, "keep" = Cancel

MAIN_TITLE = "Ivanti Secure Access Client"
ID_MAIN_CONNECT = "10104"   # 'Connect' (becomes 'Cancel' while connecting)
ID_STATUS = "10299"
ID_PROCEED = "10301"
ID_TOKEN_BOX = "10137"
ID_TOKEN_CONNECT = "10201"

# --- routes
# Every public IPv4 range goes over Wi-Fi, except these (they stay on the VPN):
NEVER_ROUTE = [
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3",
]
KEEP_ON_VPN = [             # add company PUBLIC ranges that must go through the VPN
    # "203.0.113.0/24",
]
# Interfaces that are never the "internet" interface
TUNNEL_MATCH = (r"Juniper|Pulse|Ivanti|WARP|Cloudflare|Hyper-V|vEthernet|VirtualBox|"
                r"VMware|TAP-|WireGuard|Tailscale|Fortinet|AnyConnect|Loopback")
ROUTES_BEFORE_CONNECT = True  # add routes first, so there's no internet gap after connecting
ROUTE_METRIC = 1            # minimum; raised to the interface metric automatically
PROTO_GUARD = True          # 'off' only removes routes this tool added
CHECK_TARGETS = [("8.8.8.8", 53), ("1.1.1.1", 443)]
LOG_FILE = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "VPNTool", "vpn.log")
LOG_MAX_BYTES = 1_000_000   # vpn.log is rotated to vpn.log.1 past this size
OFFLINE_WAIT = 30           # manual run: wait this long for the network before giving up

DELETE_FLAGS = ("-d", "/d", "--delete", "delete", "del", "off", "clean", "remove")
DELETE_NAME_HINTS = ("off", "del", "clean", "remove")

# Routes from v1 of this tool - cleaned up automatically
LEGACY_ROUTES = (
    "1.0.0.0/8 2.0.0.0/7 4.0.0.0/7 8.0.0.0/7 13.0.0.0/8 14.0.0.0/7 16.0.0.0/8 18.0.0.0/8 "
    "20.0.0.0/8 23.0.0.0/8 24.0.0.0/7 27.0.0.0/8 31.0.0.0/8 32.0.0.0/8 34.0.0.0/7 36.0.0.0/7 "
    "39.0.0.0/8 40.0.0.0/5 49.0.0.0/8 50.0.0.0/7 52.0.0.0/7 54.0.0.0/8 57.0.0.0/8 58.0.0.0/7 "
    "60.0.0.0/6 64.0.0.0/5 72.0.0.0/8 74.0.0.0/7 76.0.0.0/6 80.0.0.0/4 96.0.0.0/4 112.0.0.0/5 "
    "120.0.0.0/6 124.0.0.0/7 126.0.0.0/8 128.0.0.0/3 160.0.0.0/5 168.0.0.0/6 172.0.0.0/12 "
    "172.32.0.0/11 172.64.0.0/10 172.128.0.0/9 173.0.0.0/8 174.0.0.0/7 176.0.0.0/4 "
    "192.0.0.0/9 192.128.0.0/11 192.160.0.0/13 192.169.0.0/16 192.170.0.0/15 192.172.0.0/14 "
    "192.176.0.0/12 192.192.0.0/10 193.0.0.0/8 194.0.0.0/7 196.0.0.0/6 200.0.0.0/5 "
    "208.0.0.0/6 212.0.0.0/7 216.0.0.0/5"
).split()
# ============================================================================


# ================================================================== look ====
# Claude Code style: one accent colour, ● tool lines, ⎿ results, ✻ live status line.
# Accent colour: one is picked at random each run. Soft tones that read well on a dark
# background; green / red / yellow are left out because they mean ok / error / warning.
ACCENTS = {
    "claude":   (217, 119, 87),    # Claude orange
    "lavender": (177, 151, 252),
    "sky":      (110, 175, 245),
    "rose":     (236, 128, 160),
}
ACCENT_NAME = "random"            # or fix one: "claude", "lavender", "sky", "rose"
ACCENT = ACCENTS.get(ACCENT_NAME) or random.choice(list(ACCENTS.values()))
WHITE, GREEN, RED, YELLOW = (235, 235, 235), (78, 186, 101), (230, 92, 92), (230, 185, 75)
GREY, DARK = (140, 140, 140), (90, 90, 90)
# Windows Terminal has all the fancy glyphs; the old console (conhost) font does not.
FANCY = bool(os.environ.get("WT_SESSION")) or os.environ.get("TERM_PROGRAM") == "vscode"
G = {
    "star":   "✻" if FANCY else "*",
    "elbow":  "⎿" if FANCY else "└",
    "arrow":  "❯" if FANCY else ">",
    "spin":   "·✢✶✻✽✻✶✢" if FANCY else "-\\|/",
}
SPIN = G["spin"]
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
LOCK = threading.RLock()


def _enable_vt() -> bool:
    try:
        k32 = ctypes.windll.kernel32
        h = k32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not k32.GetConsoleMode(h, ctypes.byref(mode)):
            return False
        return bool(k32.SetConsoleMode(h, mode.value | 0x0004))
    except Exception:
        return False


APP_MODE = False            # True while the window/tray app is running (no console, no keys)
CANCEL = threading.Event()  # the app's Cancel button
APP_UI = None               # the running VpnApp, if any
VT = _enable_vt()
with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8")


def fg(rgb):
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m" if VT else ""


def sgr(code):
    return f"\x1b[{code}m" if VT else ""


RESET, BOLD, DIM, CLR = sgr(0), sgr(1), sgr(2), ("\x1b[K" if VT else "")
CURSOR_HIDE, CURSOR_SHOW = ("\x1b[?25l", "\x1b[?25h") if VT else ("", "")


def vlen(s: str) -> int:
    return len(ANSI_RE.sub("", s))


def cols() -> int:
    try:
        return max(60, os.get_terminal_size().columns)
    except OSError:
        return 100


def cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: max(0, n - 1)] + "…"


def out(s: str = "", end: str = "\n"):
    with LOCK:
        sys.stdout.write(s + end)
        sys.stdout.flush()


def clear_screen():
    if VT:
        out("\x1b[2J\x1b[3J\x1b[H", end="")
    else:
        os.system("cls")


def frame(lines, color=ACCENT, width=None):
    """Rounded box like Claude Code's welcome / prompt boxes. Returns printable lines."""
    inner = width or max(46, max(vlen(l) for l in lines) + 2)
    inner = min(inner, cols() - 4)
    rows = [f"{fg(color)}╭{'─' * inner}╮{RESET}"]
    for l in lines:
        rows.append(f"{fg(color)}│{RESET} {l}{' ' * max(0, inner - 1 - vlen(l))}{fg(color)}│{RESET}")
    rows.append(f"{fg(color)}╰{'─' * inner}╯{RESET}")
    return rows


def welcome(mode_text: str):
    out()
    for row in frame([
        f"{fg(ACCENT)}{G['star']}{RESET} Welcome to {BOLD}VPN Tool{RESET}!",
        "",
        f"  {fg(GREY)}{TOOL_DESCRIPTION}{RESET}",
        "",
        f"  {fg(GREY)}mode: {RESET}{mode_text}",
        f"  {fg(GREY)}{TOOL_AUTHOR} · v{TOOL_VERSION}{RESET}",
    ]):
        out(row)
    out()


def log(text):
    """Append a line to vpn.log (full detail lives here, the screen stays short)."""
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
            os.replace(LOG_FILE, LOG_FILE + ".1")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {ANSI_RE.sub('', text)}\n")
    except OSError:
        pass


class Dash:
    """
    Live status screen: redrawn in place, nothing scrolls, the header never leaves.
      header box · one row per item (VPN / Routes / Internet / Watch) ·
      'Recent' events (as many as fit) · bottom line = what's happening now
    """
    ROW_ORDER = ["VPN", "Routes", "Internet", "Watch"]

    def __init__(self, mode_text):
        self.mode_text = mode_text
        self.rows = {}                     # label -> (color, text)
        self.events = deque(maxlen=300)    # (time, text, color)
        self.act = None                    # {"verb", "detail", "t0"} while a step runs
        self.idle = ""                     # bottom line when nothing runs (watching…)
        self.bottom = None                 # bottom line override (questions, countdowns)
        self.paused = False
        self.tick = 0
        self._title = ""
        self._stop = threading.Event()
        with LOCK:
            sys.stdout.write("\x1b[2J\x1b[3J\x1b[H" + CURSOR_HIDE)
            sys.stdout.flush()
        threading.Thread(target=self._loop, daemon=True).start()

    # ---- model
    def set_row(self, label, color, text):
        self.rows[label] = (color, text)

    def event(self, text, color=GREY):
        self.events.append((time.strftime("%H:%M:%S"), text, color))
        log(text)

    # ---- drawing
    def _bottom_line(self):
        g = fg(ACCENT) + SPIN[self.tick % len(SPIN)] + RESET
        if self.bottom:
            return self.bottom
        if self.act:
            el = int(time.perf_counter() - self.act["t0"])
            d = self.act["detail"]
            info = f"{d} · {el}s" if d else f"{el}s"
            return f"{g} {fg(ACCENT)}{self.act['verb']}…{RESET} {fg(GREY)}({info} · esc to cancel){RESET}"
        if self.idle:
            return f"{g} {self.idle}"
        return ""

    def render(self):
        if self.paused:
            return
        try:
            size = os.get_terminal_size()
            w, h = max(50, size.columns), max(12, size.lines)
        except OSError:
            w, h = 100, 30
        lines = [""] + frame([
            f"{fg(ACCENT)}{G['star']}{RESET} {BOLD}VPN Tool{RESET}  {fg(GREY)}v{TOOL_VERSION}{RESET}",
            f"  {fg(GREY)}mode:{RESET} {self.mode_text}  {fg(GREY)}· {TOOL_AUTHOR}{RESET}",
        ]) + [""]
        for label in self.ROW_ORDER + [k for k in self.rows if k not in self.ROW_ORDER]:
            if label in self.rows:
                c, t = self.rows[label]
                lines.append(f"  {fg(GREY)}{label:<10}{RESET} {fg(c)}●{RESET} {t}")
        lines += ["", f"  {BOLD}Recent{RESET}"]
        room = h - len(lines) - 2          # keep a blank line + the bottom line
        evs = list(self.events)[-room:] if room > 0 else []
        for t, txt, c in evs:
            lines.append(f"  {fg(GREY)}{t}{RESET}  {fg(c)}●{RESET} {txt}")
        if not evs and room > 0:
            lines.append(f"  {fg(GREY)}nothing yet{RESET}")
        lines = lines[: h - 1]
        while len(lines) < h - 1:
            lines.append("")
        lines.append(self._bottom_line())
        body = "\n".join(cut_ansi(l, w - 1) + CLR for l in lines)
        with LOCK:
            sys.stdout.write("\x1b[H" + body)
            sys.stdout.flush()
        self._set_title()

    def _set_title(self):
        vpn = self.rows.get("VPN", (None, ""))[1].split("·")[0].strip()
        watch = self.rows.get("Watch", (None, ""))[1]
        title = "VPN Tool" + (f" · {vpn}" if vpn else "") + (f" · {watch}" if watch else "")
        if self.act:
            title = f"VPN Tool · {self.act['verb'].lower()}…"
        if title != self._title:
            self._title = title
            with LOCK:
                sys.stdout.write(f"\x1b]0;{ANSI_RE.sub('', title)}\x07")
                sys.stdout.flush()

    def _loop(self):
        while not self._stop.wait(0.15):
            self.tick += 1
            with contextlib.suppress(Exception):
                self.render()

    # ---- control
    def pause(self):
        self.paused = True
        with LOCK:
            sys.stdout.write("\x1b[2J\x1b[H" + CURSOR_SHOW)
            sys.stdout.flush()

    def resume(self):
        with LOCK:
            sys.stdout.write("\x1b[2J\x1b[H" + CURSOR_HIDE)
            sys.stdout.flush()
        self.paused = False
        self.render()

    def redraw(self):
        with LOCK:
            sys.stdout.write("\x1b[2J\x1b[3J\x1b[H")
            sys.stdout.flush()
        self.render()

    def _is_ivanti(self, hwnd):
        exe = self._exe(hwnd)
        if exe == "pulse.exe":
            return True
        if exe == "applicationframehost.exe":            # New-UX (hosts other apps too!)
            buf = ctypes.create_unicode_buffer(256)
            self.user32.GetWindowTextW(hwnd, buf, 256)
            return buf.value == MAIN_TITLE
        return False

    def stop(self):
        self._stop.set()
        global GUARD
        if GUARD is self:
            GUARD = None
        self.render()
        with LOCK:
            try:
                h = os.get_terminal_size().lines
            except OSError:
                h = 30
            sys.stdout.write(f"\x1b[{h};1H\n" + CURSOR_SHOW + "\x1b]0;VPN Tool\x07")
            sys.stdout.flush()


DASH = None   # the live screen, when one is running


def start_dash(mode_text):
    global DASH
    if VT and DASH is None:
        DASH = Dash(mode_text)


def stop_dash():
    global DASH
    if DASH:
        DASH.stop()
        DASH = None


def prompt_line(text):
    """Show a one-line question/countdown at the bottom (dash) or in place (plain)."""
    if DASH:
        DASH.bottom = text
    else:
        out("\r" + text + CLR, end="")


def say(text, color=WHITE, bullet_color=None):
    """A plain Claude-style message line:  ● text   (an event on the live screen)"""
    if DASH:
        DASH.event(text, bullet_color or color)
        return
    log(text)
    out(f"{fg(bullet_color or color)}●{RESET} {fg(color)}{text}{RESET}")


class StepFailed(Exception):
    pass


STATS = {"tokens_sent": 0}        # every TOTP code typed into Ivanti this run


STEP_ROW = {"Ivanti": "VPN", "Routes": "Routes", "Internet": "Internet",
            "Setup": "Setup", "Profile": "Profile", "Install": "Install"}


class Step:
    """
    ● Name(arg)              <- bullet blinks while running, then green/red
      ⎿  note                <- dim progress notes
         note
      ⎿  result              <- final line
    ✻ Verb… (detail · 3s)    <- live status line while running (removed at the end)
    """
    current = None

    def __init__(self, name: str, arg: str = "", verb: str = "Working"):
        self.name, self.arg, self.verb = name, arg, verb
        self.detail = ""
        self.t0 = time.perf_counter()
        self.below = 0            # lines printed under the header
        self.notes = 0
        self.done = False
        self.paused = False
        self.tick = 0
        self._stop = threading.Event()
        Step.current = self
        log(f"[{name}] start {arg}")
        if DASH:
            DASH.act = {"verb": verb, "detail": "", "t0": self.t0}
            return
        if VT:
            out(self._header(fg(WHITE)))
            self._status()
            threading.Thread(target=self._spin, daemon=True).start()
        else:
            out(ANSI_RE.sub("", self._header("")))

    # ---- drawing
    def _header(self, bullet_color, extra=""):
        arg = f"({self.arg})" if self.arg else ""
        return cut_ansi(f"{bullet_color}●{RESET} {BOLD}{self.name}{RESET}{arg}{extra}", cols() - 1)

    def _status_line(self):
        g = SPIN[self.tick % len(SPIN)]
        el = int(time.perf_counter() - self.t0)
        info = f"{self.detail} · {el}s" if self.detail else f"{el}s"
        return cut_ansi(f"{fg(ACCENT)}{g} {self.verb}…{RESET} {fg(GREY)}({info} · esc to cancel){RESET}",
                        cols() - 1)

    def _status(self):
        with LOCK:
            sys.stdout.write("\r" + self._status_line() + CLR)
            sys.stdout.flush()

    def _redraw_header(self, color):
        with LOCK:
            k = self.below + 1
            sys.stdout.write(f"\x1b[{k}A\r{self._header(color)}{CLR}\x1b[{k}B\r")
            sys.stdout.write(self._status_line() + CLR)
            sys.stdout.flush()

    def _spin(self):
        while not self._stop.wait(0.12):
            self.tick += 1
            if self.done or self.paused:
                continue
            blink = WHITE if (self.tick // 4) % 2 == 0 else DARK
            self._redraw_header(fg(blink))

    # ---- api
    def update(self, detail: str):
        self.detail = detail
        if DASH:
            if DASH.act and not self.done:
                DASH.act["detail"] = detail
            return
        if VT and not self.done and not self.paused:
            self._status()

    def _line(self, text, color=None):
        prefix = f"  {fg(GREY)}{G['elbow']}{RESET}  " if self.notes == 0 else "     "
        self.notes += 1
        return cut_ansi(prefix + (fg(color) if color else fg(GREY)) + text + RESET, cols() - 1)

    def note(self, text: str, color=None):
        log(f"[{self.name}] {text}")
        if DASH:
            if color in (YELLOW, RED):         # warnings are worth keeping on screen
                DASH.event(text, color)
            elif DASH.act and not self.done:   # normal progress: just flash it
                DASH.act["detail"] = text
            return
        line = self._line(text, color)
        if VT:
            with LOCK:
                sys.stdout.write("\r" + CLR + line + "\n")
                self.below += 1
                if not self.paused:
                    sys.stdout.write(self._status_line() + CLR)
                sys.stdout.flush()
        else:
            out(line)

    def pause(self):
        self.paused = True
        if DASH:
            DASH.pause()
            return
        if VT:
            out("\r" + CLR, end="")

    def resume(self):
        self.paused = False
        if DASH:
            DASH.resume()
            return
        if VT:
            self._status()

    def _finish(self, bullet, text, color):
        self.done = True
        self._stop.set()
        Step.current = None
        el = time.perf_counter() - self.t0
        log(f"[{self.name}] {'OK' if bullet == GREEN else 'FAILED' if bullet == RED else 'DONE'}: {text} ({el:.1f}s)")
        if DASH:
            DASH.act = None
            DASH.set_row(STEP_ROW.get(self.name, self.name), bullet, text)
            if bullet in (RED, YELLOW):
                DASH.event(f"{STEP_ROW.get(self.name, self.name)}: {text}", bullet)
            return
        el = time.perf_counter() - self.t0
        result = self._line(f"{text}{fg(DARK)}  {el:.1f}s", color or WHITE)
        if VT:
            with LOCK:
                k = self.below + 1
                sys.stdout.write(f"\r{CLR}\x1b[{k}A\r{self._header(fg(bullet))}{CLR}\x1b[{k}B\r")
                sys.stdout.write(result + "\n\n")
                sys.stdout.flush()
        else:
            out(ANSI_RE.sub("", result))
            out()

    def ok(self, text):
        self._finish(GREEN, text, None)

    def warn(self, text):
        self._finish(YELLOW, text, YELLOW)

    def fail(self, text):
        self._finish(RED, text, RED)

    def skip(self, text):
        self._finish(GREY, text, GREY)


def cut_ansi(s: str, n: int) -> str:
    """Truncate a string with colour codes to n visible characters."""
    if vlen(s) <= n:
        return s
    res, seen, i = [], 0, 0
    while i < len(s) and seen < n - 1:
        m = ANSI_RE.match(s, i)
        if m:
            res.append(m.group())
            i = m.end()
            continue
        res.append(s[i])
        seen += 1
        i += 1
    return "".join(res) + "…" + RESET


def read_key():
    """'up', 'down', 'enter', 'esc', a digit, or another char."""
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        return {"H": "up", "P": "down"}.get(msvcrt.getwch(), "")
    return {"\r": "enter", "\x1b": "esc", "\x03": "esc"}.get(ch, ch)


def key_pressed() -> bool:
    if msvcrt and msvcrt.kbhit():
        while msvcrt.kbhit():
            msvcrt.getwch()
        return True
    return False


def esc_pressed() -> bool:
    if CANCEL.is_set():
        CANCEL.clear()
        return True
    if APP_MODE:
        return False
    if msvcrt and msvcrt.kbhit():
        return msvcrt.getwch() in ("\x1b", "\x03")
    return False


def choose(question: str, options, default=0):
    """Claude-style picker: ❯ arrow keys / number, Enter to confirm. Erases itself."""
    idx = default

    def rows():
        lines = [f"{BOLD}{question}{RESET}", ""]
        for i, o in enumerate(options):
            if i == idx:
                lines.append(f"{fg(ACCENT)}{G['arrow']} {i + 1}. {o}{RESET}")
            else:
                lines.append(f"  {fg(GREY)}{i + 1}.{RESET} {o}")
        lines += ["", f"{fg(GREY)}↑/↓ or number · enter to select · esc to cancel{RESET}"]
        return frame(lines, color=GREY)

    drawn = rows()
    out("\n".join(drawn))
    while True:
        k = read_key()
        if k == "up":
            idx = (idx - 1) % len(options)
        elif k == "down":
            idx = (idx + 1) % len(options)
        elif k.isdigit() and 1 <= int(k) <= len(options):
            idx = int(k) - 1
            k = "enter"
        elif k == "esc":
            raise KeyboardInterrupt
        if VT:
            out(f"\x1b[{len(drawn)}A\r", end="")
            drawn = rows()
            out("\n".join(r + CLR for r in drawn))
        if k == "enter":
            if VT:
                out(f"\x1b[{len(drawn)}A\r\x1b[J", end="")   # erase the picker
            return idx


def ask_watch() -> bool:
    """Ask 'keep watching?' with a timeout. Remembers the last answer and uses it
    as the default: y / n = answer (saved), Enter or timeout = default, Esc = no this time."""
    if not msvcrt:
        return False
    default = bool(load_settings().get("watch", False))
    q = f"{fg(ACCENT)}?{RESET} Keep watching and auto-reconnect if the VPN drops?"
    choices = "Y / n" if default else "y / N"
    then = "watching" if default else "closing"

    def answer(yes, saved):
        if DASH:
            DASH.bottom = None
            DASH.event(f"keep watching: {'yes' if yes else 'no'}{' (remembered)' if saved else ''}",
                       GREEN if yes else GREY)
        else:
            out(f"\r{q} {fg(GREEN) if yes else fg(GREY)}{'yes' if yes else 'no'}{RESET}"
                f"{fg(GREY)}{' (remembered)' if saved else ''}{RESET}{CLR}\n")
        return yes

    end = time.time() + WATCH_PROMPT_SECONDS
    while time.time() < end:
        left = int(end - time.time()) + 1
        prompt_line(f"{q} {fg(GREY)}({choices} · {then} in {left}s){RESET}")
        if msvcrt.kbhit():
            ch = msvcrt.getwch().lower()
            if ch in ("y", "n"):
                save_settings(watch=(ch == "y"))
                return answer(ch == "y", True)
            if ch == "\r":
                return answer(default, False)
            if ch == "\x1b":
                return answer(False, False)
        time.sleep(0.1)
    return answer(default, False)


def fmt_dur(sec: float) -> str:
    sec = int(sec)
    h, m, s_ = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}h {m:02d}m" if h else (f"{m}m {s_:02d}s" if m else f"{s_}s")


def watch_loop(nif, stop_event=None):
    """Stay open: re-check every WATCH_INTERVAL s, reconnect + re-route when needed."""
    say(f"Watching the VPN · checks every {WATCH_INTERVAL}s", WHITE, ACCENT)
    if not DASH:
        out()
    started = up_since = time.time()
    reconnects, next_check, tick = 0, time.time() + WATCH_INTERVAL, 0
    fails, token_fails, offline = 0, [], False
    down_since = time.time()
    state = "connected"

    def status():
        g = SPIN[tick % len(SPIN)]
        info = (f"{state} · up {fmt_dur(time.time() - up_since)}" if state == "connected"
                else f"{state} · for {fmt_dur(time.time() - down_since)}")
        if reconnects:
            info += f" · {reconnects} reconnect{'s' if reconnects > 1 else ''}"
        if fails:
            info = f"{state} · retry {fails}/{WATCH_MAX_FAILS} in {fmt_dur(max(0, next_check - time.time()))}"
        if DASH:
            DASH.set_row("Watch", GREEN if state == "connected" else YELLOW, info)
            DASH.idle = f"{fg(ACCENT)}Watching…{RESET} {fg(GREY)}(esc to stop · r to redraw){RESET}"
            return
        line = f"{fg(ACCENT)}{g} Watching…{RESET} {fg(GREY)}({info} · esc to stop){RESET}"
        out("\r" + cut_ansi(line, cols() - 1) + CLR, end="")

    def event(text, color=YELLOW):
        if DASH:
            DASH.event(text, color)
            return
        out("\r" + CLR, end="")
        say(f"{time.strftime('%H:%M:%S')}  {text}", WHITE, color)
        out()

    while True:
        tick += 1
        status()
        key = msvcrt.getwch().lower() if (msvcrt and not APP_MODE and msvcrt.kbhit()) else ""
        if key == "r" and DASH:
            DASH.redraw()
        if stop_event is not None and stop_event.is_set():
            key = "\x1b"
        if key in ("\x1b", "\x03"):
            if not DASH:
                out("\r" + CLR, end="")
            say(f"Stopped watching after {fmt_dur(time.time() - started)}"
                f" · {reconnects} reconnect{'' if reconnects == 1 else 's'}.", GREY, GREY)
            if DASH:
                DASH.set_row("Watch", GREY, "stopped")
                DASH.idle = ""
            return
        if time.time() < next_check:
            time.sleep(0.12)
            continue
        next_check = time.time() + WATCH_INTERVAL
        try:
            if not tunnel_adapter():
                # ---- VPN down: only try when the VPN server can actually be reached
                ok, why = reach_check(vpn_server_host())
                if not ok:
                    if not offline:
                        event(f"VPN down · {why} - waiting, won't try until it's back")
                        offline, down_since = True, time.time()
                    state = f"waiting · {why}"
                    continue                      # not a failed attempt: nothing was tried
                if offline:
                    event("Network is back - reconnecting", GREEN)
                    offline = False
                else:
                    if not fails:
                        down_since = time.time()
                    event("VPN dropped - reconnecting" if not fails
                          else f"reconnect attempt {fails + 1}/{WATCH_MAX_FAILS}")
                state = "reconnecting"
                tokens_before = STATS["tokens_sent"]
                if ROUTES_BEFORE_CONNECT:
                    with contextlib.suppress(Exception):
                        _, d_, a_ = plan(nif, forward_table())
                        if d_ or a_:
                            nif = step_routes(prefer=nif, why="restoring routes before reconnecting") or nif
                if step_vpn(max_tries=WATCH_TOKEN_TRIES, offline_wait=0):
                    new = step_routes(prefer=nif)
                    if new:
                        nif = new
                        step_check(nif)
                    reconnects += 1
                    fails = 0
                    event(f"Back online after {fmt_dur(time.time() - down_since)}", GREEN)
                    up_since, state = time.time(), "connected"
                    continue

                # ---- failed: protect the account before trying again
                fails += 1
                state = "disconnected"
                if STATS["tokens_sent"] > tokens_before:
                    token_fails.append(time.time())
                token_fails[:] = [t for t in token_fails if time.time() - t < 3600]
                if len(token_fails) >= WATCH_MAX_TOKEN_FAILS:
                    stop_reason = (f"{len(token_fails)} logins with a code failed within an hour - "
                                   "stopped so your account doesn't get locked")
                elif fails >= WATCH_MAX_FAILS:
                    stop_reason = f"{fails} reconnects failed in a row - the server may be down"
                else:
                    wait = WATCH_BACKOFF[min(fails - 1, len(WATCH_BACKOFF) - 1)]
                    event(f"Reconnect failed - next try in {fmt_dur(wait)}", RED)
                    next_check = time.time() + wait
                    continue
                out("\a", end="")                         # beep
                event(f"Stopped watching: {stop_reason}.", RED)
                say("Check the VPN manually, then run  vpn watch  again.", GREY, GREY)
                if DASH:
                    DASH.set_row("Watch", RED, "stopped - " + stop_reason)
                    DASH.idle = ""
                return

            # ---- VPN up: are our routes still right? (Wi-Fi change, Ivanti reset them...)
            ifs = internet_interfaces()
            cur = next((i for i in ifs if i.index == nif.index), None)
            if cur is None or cur.gateway != nif.gateway:
                event("network changed - re-applying routes")
                new = step_routes(prefer=nif)
                if new:
                    nif = new
                    step_check(nif)
                continue
            _, to_delete, to_add = plan(nif, forward_table())
            if to_delete or to_add:
                event(f"{len(to_add)} routes missing - re-applying")
                new = step_routes(prefer=nif)
                if new:
                    nif = new
        except KeyboardInterrupt:
            raise
        except Exception as e:
            event(f"check failed: {type(e).__name__}: {e}", RED)


def finish(ok: bool, started: float, summary: str, watch_nif=None, watch=False):
    took = time.perf_counter() - started
    say(summary, WHITE if ok else RED, GREEN if ok else RED)
    if not DASH:
        out()
    if ok and watch_nif is not None and (watch or ask_watch()):
        watch_loop(watch_nif)
        took = time.perf_counter() - started
    end = time.time() + FINAL_DELAY_SECONDS
    kept = False
    while time.time() < end:
        left = int(end - time.time()) + 1
        prompt_line(f"{fg(GREY)}  {fmt_dur(took)} · closing in {left}s · any key to keep open{RESET}")
        if key_pressed():
            kept = True
            break
        time.sleep(0.1)
    if kept and msvcrt:
        prompt_line(f"{fg(GREY)}  {fmt_dur(took)} · press any key to exit{RESET}")
        msvcrt.getwch()
    stop_dash()
    out(CURSOR_SHOW if VT else "")
    os._exit(0 if ok else 1)


# ================================================================ network ===
DWORD = wintypes.DWORD
NO_ERROR, ERROR_OBJECT_ALREADY_EXISTS = 0, 5010
MIB_IPROUTE_TYPE_INDIRECT, MIB_IPPROTO_NETMGMT = 4, 3
IF_TYPE_IEEE80211, IF_TYPE_SOFTWARE_LOOPBACK = 71, 24
IF_OPER_CONNECTED, IF_OPER_OPERATIONAL = 4, 5
CREATE_NO_WINDOW = 0x08000000

iphlpapi = ctypes.WinDLL("iphlpapi.dll") if os.name == "nt" else None


class MIB_IPFORWARDROW(ctypes.Structure):
    _fields_ = [(n, DWORD) for n in (
        "dwForwardDest", "dwForwardMask", "dwForwardPolicy", "dwForwardNextHop",
        "dwForwardIfIndex", "dwForwardType", "dwForwardProto", "dwForwardAge",
        "dwForwardNextHopAS", "dwForwardMetric1", "dwForwardMetric2",
        "dwForwardMetric3", "dwForwardMetric4", "dwForwardMetric5")]


class MIB_IFROW(ctypes.Structure):
    _fields_ = [("wszName", wintypes.WCHAR * 256)] + [(n, DWORD) for n in (
        "dwIndex", "dwType", "dwMtu", "dwSpeed", "dwPhysAddrLen")] + [
        ("bPhysAddr", ctypes.c_ubyte * 8)] + [(n, DWORD) for n in (
        "dwAdminStatus", "dwOperStatus", "dwLastChange", "dwInOctets", "dwInUcastPkts",
        "dwInNUcastPkts", "dwInDiscards", "dwInErrors", "dwInUnknownProtos", "dwOutOctets",
        "dwOutUcastPkts", "dwOutNUcastPkts", "dwOutDiscards", "dwOutErrors", "dwOutQLen",
        "dwDescrLen")] + [("bDescr", ctypes.c_ubyte * 256)]


def ip_to_dword(ip: str) -> int:
    return int.from_bytes(socket.inet_aton(ip), "little")


def dword_to_ip(v: int) -> str:
    return socket.inet_ntoa(int(v).to_bytes(4, "little"))


def _read_table(fn, row_type):
    size = wintypes.ULONG(0)
    fn(None, ctypes.byref(size), False)
    buf = ctypes.create_string_buffer(size.value)
    rc = fn(buf, ctypes.byref(size), False)
    if rc != NO_ERROR:
        raise OSError(f"{fn.__name__} failed with {rc}")
    count = ctypes.cast(buf, ctypes.POINTER(DWORD)).contents.value
    raw = (row_type * count).from_buffer(buf, ctypes.sizeof(DWORD))
    rows = []
    for i in range(count):
        r = row_type()
        ctypes.memmove(ctypes.byref(r), ctypes.byref(raw[i]), ctypes.sizeof(r))
        rows.append(r)
    return rows


def forward_table():
    return _read_table(iphlpapi.GetIpForwardTable, MIB_IPFORWARDROW)


def if_table():
    return _read_table(iphlpapi.GetIfTable, MIB_IFROW)


def if_row(index: int) -> MIB_IFROW:
    r = MIB_IFROW()
    r.dwIndex = index
    rc = iphlpapi.GetIfEntry(ctypes.byref(r))
    if rc != NO_ERROR:
        raise OSError(f"GetIfEntry({index}) failed with {rc}")
    return r


def if_descr(r: MIB_IFROW) -> str:
    raw = bytes(r.bDescr[: min(r.dwDescrLen, 256)])
    return raw.split(b"\x00")[0].decode("mbcs", errors="replace").strip()


def if_alias(index: int) -> str:
    """Friendly name like 'Wi-Fi' or 'Ethernet 5'."""
    try:
        luid = ctypes.c_uint64()
        if iphlpapi.ConvertInterfaceIndexToLuid(DWORD(index), ctypes.byref(luid)) != NO_ERROR:
            return ""
        buf = ctypes.create_unicode_buffer(257)
        if iphlpapi.ConvertInterfaceLuidToAlias(ctypes.byref(luid), buf, ctypes.c_size_t(257)) != NO_ERROR:
            return ""
        return buf.value
    except Exception:
        return ""


class NetIf:
    def __init__(self, index, descr, gateway, wireless, default_metric=0):
        self.index, self.descr, self.gateway = int(index), descr, gateway
        self.wireless = wireless
        self.default_metric = default_metric
        self.alias = if_alias(self.index) or descr

    @property
    def is_tunnel(self):
        return bool(re.search(TUNNEL_MATCH, f"{self.descr} {self.alias}", re.I))

    def short(self):
        return f"{self.alias} · {self.gateway}"

    def __str__(self):
        return f"{self.alias} ({cut(self.descr, 34)}) · gw {self.gateway} · #{self.index}"


def internet_interfaces():
    """Interfaces with a real default gateway, tunnels/virtual ones filtered out."""
    seen = {}
    for row in forward_table():
        if row.dwForwardDest == 0 and row.dwForwardMask == 0 and row.dwForwardNextHop:
            seen.setdefault((row.dwForwardIfIndex, row.dwForwardNextHop), row.dwForwardMetric1)
    result = []
    for (idx, hop), metric in seen.items():
        try:
            r = if_row(idx)
        except OSError:
            continue
        if r.dwType == IF_TYPE_SOFTWARE_LOOPBACK:
            continue
        descr = if_descr(r)
        wifi = r.dwType == IF_TYPE_IEEE80211 or re.search(r"wi-?fi|wireless|wlan", descr, re.I)
        nif = NetIf(idx, descr, dword_to_ip(hop), bool(wifi), metric)
        if not nif.is_tunnel:
            result.append(nif)
    return result


def tunnel_adapter():
    """Description of the Ivanti adapter if it is up, else None."""
    try:
        for r in if_table():
            d = if_descr(r)
            if re.search(ADAPTER_MATCH, d, re.I) and r.dwOperStatus in (IF_OPER_CONNECTED, IF_OPER_OPERATIONAL):
                return re.sub(r"-\w+ .*$", "", d)   # drop filter-driver suffixes
    except Exception:
        pass
    return None


# ------------------------------------------------------------- route set ---
def wanted_routes():
    """All public IPv4 minus NEVER_ROUTE and KEEP_ON_VPN, as few CIDRs as possible."""
    nets = [ipaddress.ip_network("0.0.0.0/0")]
    for ex in map(ipaddress.ip_network, NEVER_ROUTE + KEEP_ON_VPN):
        nxt = []
        for n in nets:
            if n.overlaps(ex):
                if ex.subnet_of(n):
                    nxt.extend(n.address_exclude(ex))
                # n fully inside ex -> dropped
            else:
                nxt.append(n)
        nets = nxt
    return sorted(ipaddress.collapse_addresses(nets))


def _key(net):
    return ip_to_dword(str(net.network_address)), ip_to_dword(str(net.netmask))


def plan(nif: NetIf, table):
    want = {_key(n): n for n in wanted_routes()}
    legacy = {_key(ipaddress.ip_network(c)) for c in LEGACY_ROUTES} - set(want)
    gw = ip_to_dword(nif.gateway)
    to_delete, to_add, ok = [], [], set()
    for row in table:
        k = (row.dwForwardDest, row.dwForwardMask)
        if k in want:
            if row.dwForwardNextHop == gw and row.dwForwardIfIndex == nif.index:
                ok.add(k)
            else:
                to_delete.append(row)
        elif k in legacy and row.dwForwardProto == MIB_IPPROTO_NETMGMT:
            to_delete.append(row)
    to_add = [n for k, n in want.items() if k not in ok]
    return want, to_delete, to_add


def apply_api(nif: NetIf, to_delete, to_add):
    fails = []
    for row in to_delete:
        rc = iphlpapi.DeleteIpForwardEntry(ctypes.byref(row))
        if rc != NO_ERROR:
            fails.append(rc)
    metric = max(ROUTE_METRIC, nif.default_metric)
    for net in to_add:
        row = MIB_IPFORWARDROW()
        row.dwForwardDest, row.dwForwardMask = _key(net)
        row.dwForwardNextHop = ip_to_dword(nif.gateway)
        row.dwForwardIfIndex = nif.index
        row.dwForwardType = MIB_IPROUTE_TYPE_INDIRECT
        row.dwForwardProto = MIB_IPPROTO_NETMGMT
        row.dwForwardMetric1 = metric
        rc = iphlpapi.CreateIpForwardEntry(ctypes.byref(row))
        if rc == ERROR_OBJECT_ALREADY_EXISTS:
            rc = iphlpapi.SetIpForwardEntry(ctypes.byref(row))
        if rc != NO_ERROR:
            fails.append(rc)
    return fails


def _route_exe(args):
    return subprocess.run(["route"] + args, capture_output=True, text=True,
                          creationflags=CREATE_NO_WINDOW).returncode


def apply_route_exe(nif: NetIf):
    from concurrent.futures import ThreadPoolExecutor
    nets = wanted_routes()
    every = {str(n) for n in nets} | set(LEGACY_ROUTES)
    with ThreadPoolExecutor(12) as ex:
        list(ex.map(lambda c: _route_exe(["delete", *c.split("/")[0:1],
                                          "mask", str(ipaddress.ip_network(c).netmask)]), every))
        rcs = list(ex.map(lambda n: _route_exe(["add", str(n.network_address), "mask",
                                                str(n.netmask), nif.gateway,
                                                "if", str(nif.index)]), nets))
    return sum(1 for rc in rcs if rc != 0)


def tool_routes(table):
    keys = {_key(n) for n in wanted_routes()} | {_key(ipaddress.ip_network(c)) for c in LEGACY_ROUTES}
    return [r for r in table if (r.dwForwardDest, r.dwForwardMask) in keys
            and (not PROTO_GUARD or r.dwForwardProto == MIB_IPPROTO_NETMGMT)]


def best_if_for(ip: str):
    idx = DWORD(0)
    if iphlpapi.GetBestInterface(DWORD(ip_to_dword(ip)), ctypes.byref(idx)) == NO_ERROR:
        return idx.value
    return None


def tcp_ms(host, port, timeout=2.5):
    t = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return (time.perf_counter() - t) * 1000
    except OSError:
        return None


def vpn_server_host(profile=None):
    """Host of the Ivanti server for this profile (or the saved / only one), from connstore."""
    profs = ivanti_profiles()
    want = profile or load_settings().get("profile")
    for n, h in profs:
        if n == want and h:
            return h
    return profs[0][1] if len(profs) == 1 and profs[0][1] else None


def reach_check(host):
    """(ok, reason). ok = the VPN server answers on 443 (or, if unknown, the internet works)."""
    internet = lambda: any(tcp_ms(h, p, 3) is not None for h, p in CHECK_TARGETS)
    if host:
        if tcp_ms(host, 443, 4) is not None:
            return True, ""
        return False, (f"VPN server {host} not reachable (internet works)" if internet()
                       else "no internet")
    return (True, "") if internet() else (False, "no internet")


# ================================================================ Ivanti ===
def pulse_exe():
    for exe in PULSE_EXE_CANDIDATES:
        if os.path.exists(exe):
            return exe
    raise StepFailed("Pulse.exe not found - fix PULSE_EXE_CANDIDATES")


def _uia():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from pywinauto import Application
    return Application


def pulse_windows(Application):
    try:
        app = Application(backend="uia").connect(path="Pulse.exe", timeout=3)
        user32 = ctypes.windll.user32
        return [w for w in app.windows() if user32.IsWindowVisible(w.handle)]
    except Exception:
        return []


def to_background(win) -> bool:
    """If an Ivanti window grabbed the keyboard, give it back to the app you were using.
    The window stays visible (not minimized) - Ivanti hides its controls when minimized.
    Returns True if it had the focus."""
    if not IVANTI_IN_BACKGROUND:
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = getattr(win, "handle", win)
        if not hwnd:
            return False
        if user32.IsIconic(hwnd):                 # minimized (older version did that)
            user32.ShowWindow(hwnd, 4)            # SW_SHOWNOACTIVATE: restore, don't focus
            return False
        if user32.GetForegroundWindow() == hwnd:
            user32.ShowWindow(hwnd, 6)            # SW_MINIMIZE: focus goes to your app...
            user32.ShowWindow(hwnd, 4)            # ...then show it again without focus
            return True
    except Exception:
        pass
    return False


def find_ctrl(win, aid, ctype=None, name=None):
    for c in win.descendants():
        i = c.element_info
        if i.automation_id != aid:
            continue
        if ctype and i.control_type != ctype:
            continue
        if name and (i.name or "").strip().lower() != name.lower():
            continue
        return c
    return None


def main_status(win):
    for c in win.descendants(control_type="Text"):
        if c.element_info.automation_id == ID_STATUS:
            t = (c.element_info.name or "").strip().lower()
            if t in ("connected", "connecting", "disconnected", "waiting to connect"):
                return t
    return ""


def totp_secret():
    import keyring
    return keyring.get_password(KEYRING_SERVICE, "totp")


def fresh_code(secret, last, step):
    import pyotp
    totp = pyotp.TOTP(secret)
    while True:
        left = totp.interval - (time.time() % totp.interval)
        code = totp.now()
        if left >= TOTP_MIN_LEFT and code != last:
            return code
        step.update(f"waiting {int(left) + 1}s for a fresh code")
        time.sleep(min(left + 0.3, 1.0))


def ivanti_profiles():
    """[(name, host)] from Ivanti's connection store. Empty list if it can't be read."""
    for path in CONNSTORE_CANDIDATES:
        try:
            with open(path, encoding="utf-8", errors="ignore") as f:
                text = f.read()
        except OSError:
            continue
        found = []
        for block in re.findall(r'\bive\s+"[^"]*"\s*\{(.*?)\n\}', text, re.S):
            name = re.search(r'friendly-name:\s*"([^"]+)"', block)
            uri = re.search(r'\buri:\s*"([^"]+)"', block)
            if name and name.group(1) not in [n for n, _ in found]:
                host = re.sub(r"^\w+://", "", uri.group(1)).split("/")[0] if uri else ""
                found.append((name.group(1), host))
        if found:
            return found
    return []


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(**kw):
    data = load_settings()
    data.update(kw)
    with contextlib.suppress(OSError):
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)


def pick_profile(s: Step, force=False):
    """Return (profile name or None, all names). Asks once, then remembers."""
    profs = ivanti_profiles()
    names = [n for n, _ in profs]
    saved = load_settings().get("profile")
    if not profs:
        return saved, []                       # unknown list: single-profile behaviour
    if len(profs) == 1 and not force:
        return names[0], names
    if APP_MODE:                                # the app picks the connection in its own menu
        pick = saved if saved in names else names[0]
        save_settings(profile=pick)
        return pick, names
    if saved in names and not force:
        if not msvcrt:
            return saved, names
        end = time.time() + PROFILE_COUNTDOWN
        while time.time() < end:
            s.update(f"using {saved} in {int(end - time.time()) + 1}s · any key to choose")
            if key_pressed():
                break
            time.sleep(0.1)
        else:
            return saved, names

    s.pause()
    try:
        default = names.index(saved) if saved in names else 0
        width = max(len(n) for n in names)
        options = [f"{n:<{width}}  {fg(GREY)}{h}{RESET}" for n, h in profs]
        i = choose("Which Ivanti connection?", options, default)
    finally:
        s.resume()
    save_settings(profile=names[i])
    s.note(f"{names[i]} saved as default - you get {PROFILE_COUNTDOWN}s to change it next time")
    return names[i], names


STATUS_WORDS = ("connected", "connecting", "disconnected", "waiting to connect",
                "disconnecting", "reconnecting")


def profile_row(win, profile, names):
    """
    Controls in the main-window row of `profile`, matched by screen position, so a
    button is only used if it sits on the same row as the profile's name.
    Returns ({'connect': btn, 'cancel': btn, ...}, status) or (None, "") if not found.
    """
    tops = []
    for c in win.descendants(control_type="Text"):
        n = (c.element_info.name or "").strip()
        if n in names:
            with contextlib.suppress(Exception):
                tops.append((c.rectangle().top, n))
    tops.sort()
    mine = [t for t, n in tops if n == profile]
    if not mine:
        return None, ""
    top = mine[0]
    later = [t for t, n in tops if t > top + 4 and n != profile]
    bottom = later[0] if later else top + 70
    buttons, status = {}, ""
    for c in win.descendants():
        i = c.element_info
        try:
            r = c.rectangle()
        except Exception:
            continue
        cy = (r.top + r.bottom) // 2
        if not (top - 4 <= cy < bottom):
            continue
        name = (i.name or "").strip().lower()
        if i.control_type == "Button" and name in ("connect", "disconnect", "cancel"):
            buttons.setdefault(name, c)
        elif i.control_type == "Text" and name in STATUS_WORDS and not status:
            status = name
    return buttons, status


def ask_secret(step: Step) -> str:
    """First run: ask for the TOTP secret right here, check it, save it."""
    import keyring
    import pyotp
    if APP_MODE and APP_UI:
        secret = APP_UI.ask_secret()
        if not secret:
            raise StepFailed("no TOTP secret entered")
        keyring.set_password(KEYRING_SERVICE, "totp", secret)
        step.note("TOTP secret saved to Windows Credential Manager")
        return secret
    step.pause()
    try:
        out(f"\n  {fg(ACCENT)}?{RESET} {BOLD}First run - paste your TOTP secret{RESET}")
        out(f"    {fg(GREY)}Authenticator extension → Settings → Backup → the text after 'secret='{RESET}")
        if VT:
            out(CURSOR_SHOW, end="")
        for _ in range(3):
            secret = getpass.getpass(f"    {fg(ACCENT)}>{RESET} ").replace(" ", "").strip()
            try:
                code = pyotp.TOTP(secret).now()
                break
            except Exception:
                out(f"    {fg(RED)}not a valid base32 secret, try again{RESET}")
        else:
            raise StepFailed("no valid TOTP secret entered")
        if VT:
            out(CURSOR_HIDE, end="")
        keyring.set_password(KEYRING_SERVICE, "totp", secret)
        out(f"    {fg(GREEN)}saved{RESET} {fg(GREY)}· current code {code[:3]} {code[3:]} - should match the extension{RESET}\n")
        step.below += 5      # lines printed under the header
    finally:
        step.resume()
    step.note("TOTP secret saved to Windows Credential Manager")
    return secret


def ensure_pulse_service(step: Step):
    """Start the Ivanti background service if it is stopped (we run as admin)."""
    try:
        q = subprocess.run(["sc", "query", PULSE_SERVICE], capture_output=True, text=True,
                           creationflags=CREATE_NO_WINDOW).stdout
    except Exception:
        return
    if "STOPPED" in q:
        step.note("Ivanti service was stopped - starting it", YELLOW)
        step.update("starting Ivanti service")
        subprocess.run(["sc", "start", PULSE_SERVICE], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)
        for _ in range(15):
            time.sleep(1)
            q = subprocess.run(["sc", "query", PULSE_SERVICE], capture_output=True, text=True,
                               creationflags=CREATE_NO_WINDOW).stdout
            if "RUNNING" in q:
                return


def pulse_running() -> bool:
    try:
        r = subprocess.run(["tasklist", "/fi", "imagename eq Pulse.exe", "/nh"],
                           capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        return "pulse.exe" in r.stdout.lower()
    except Exception:
        return False


def start_pulse(step: Step, restart=False, show=True) -> bool:
    """Start / restart Ivanti. Returns True if its main window was asked to show."""
    if restart:
        step.update("restarting Ivanti")
        h = find_newux_hwnd()
        if h:
            with contextlib.suppress(Exception):
                press(s_find(snapshot(h), "Button", "Close Ivanti Secure Access Client"))
        subprocess.run(["taskkill", "/f", "/im", "Pulse.exe"], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)
        time.sleep(2)
    elif not pulse_running():
        step.note("Ivanti wasn't running - starting it")
    elif not show:
        step.update("waiting for Ivanti")
        return False                     # running already: don't pop its window up yet
    subprocess.Popen([pulse_exe(), "-show"])
    step.update("opening Ivanti")
    return True


GUARD = None   # the running FocusGuard, if any


class FocusGuard:
    """While connecting: if an Ivanti window takes the keyboard, give it straight back
    to the app you were using (checks 20x per second)."""

    def __init__(self, step: Step):
        self.step = step
        self.user32 = ctypes.windll.user32
        self.k32 = ctypes.windll.kernel32
        self.names = {}                  # pid -> exe name
        self.last_user = None            # last non-Ivanti foreground window
        self.count = 0
        self.paused = False              # True while the script itself types into Ivanti
        self._stop = threading.Event()
        global GUARD
        GUARD = self
        threading.Thread(target=self._run, daemon=True).start()

    def _exe(self, hwnd):
        pid = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        p = pid.value
        if p not in self.names:
            name = ""
            h = self.k32.OpenProcess(0x1000, False, p)      # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                buf = ctypes.create_unicode_buffer(520)
                size = wintypes.DWORD(520)
                if self.k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    name = os.path.basename(buf.value).lower()
                self.k32.CloseHandle(h)
            self.names[p] = name
        return self.names[p]

    def _run(self):
        while not self._stop.wait(0.05):
            try:
                fg = self.user32.GetForegroundWindow()
                if not fg:
                    continue
                if self.paused or not self._is_ivanti(fg):
                    if not self._is_ivanti(fg):
                        self.last_user = fg
                    continue
                if self.last_user and self.user32.IsWindow(self.last_user):
                    # minimize -> Windows activates the next window (yours), then show it
                    # again without focus so the script can still work on it
                    self.user32.ShowWindow(fg, 6)
                    self.user32.ShowWindow(fg, 4)
                    self.count += 1
                    if self.count == 1:
                        self.step.note("Ivanti grabbed the keyboard - gave it back to your app")
            except Exception:
                pass

    def stop(self):
        self._stop.set()


# ------------------------------------------------------- fast UI reading ---
# Reading Ivanti control-by-control is slow (every property is a separate call into
# Ivanti). Instead each pass takes ONE snapshot per window: all controls with name,
# type, id, enabled state and position, fetched in a single cached UI Automation call.
# Actions (press, fill) then go to the one control that needs it.

UI_POLL = 0.4               # seconds between passes while connecting


class Ctl:
    __slots__ = ("name", "ctype", "aid", "cls", "enabled", "rect", "el", "_w")

    def __init__(self, name, ctype, aid, cls, enabled, rect, el=None, wrapper=None):
        self.name, self.ctype, self.aid, self.cls = (name or "").strip(), ctype, aid or "", cls or ""
        self.enabled, self.rect, self.el, self._w = enabled, rect, el, wrapper

    def wrap(self):
        """A pywinauto wrapper for actions (created only when needed)."""
        if self._w is None:
            from pywinauto.uia_element_info import UIAElementInfo
            from pywinauto.controls.uiawrapper import UIAWrapper
            self._w = UIAWrapper(UIAElementInfo(self.el))
        return self._w

    def center_y(self):
        return (self.rect[1] + self.rect[3]) // 2


_IUIA = None
_CT_NAMES = {}


def _iuia():
    global _IUIA, _CT_NAMES
    if _IUIA is None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from pywinauto.uia_defines import IUIA
        _IUIA = IUIA()
        _CT_NAMES = dict(getattr(_IUIA, "known_control_type_ids", {}) or
                         {v: k for k, v in getattr(_IUIA, "known_control_types", {}).items()})
    return _IUIA


def wrap_hwnd(hwnd):
    from pywinauto.uia_element_info import UIAElementInfo
    from pywinauto.controls.uiawrapper import UIAWrapper
    return UIAWrapper(UIAElementInfo(hwnd))


def snapshot(hwnd):
    """All controls of a window in one cached call (falls back to the slow walk)."""
    try:
        iuia = _iuia()
        root = iuia.iuia.ElementFromHandle(hwnd)
        cr = iuia.iuia.CreateCacheRequest()
        for pid in (30005, 30003, 30011, 30012, 30010, 30001):   # Name, ControlType, AutomationId,
            cr.AddProperty(pid)                                     # ClassName, IsEnabled, BoundingRect
        arr = root.FindAllBuildCache(4, iuia.true_condition, cr)  # 4 = TreeScope_Descendants
        res = []
        for i in range(arr.Length):
            e = arr.GetElement(i)
            r = e.CachedBoundingRectangle
            res.append(Ctl(e.CachedName, _CT_NAMES.get(e.CachedControlType, ""), e.CachedAutomationId,
                           e.CachedClassName, bool(e.CachedIsEnabled),
                           (r.left, r.top, r.right, r.bottom), el=e))
        return res
    except Exception:
        res = []
        for c in wrap_hwnd(hwnd).descendants():
            i = c.element_info
            try:
                r = c.rectangle()
                rect = (r.left, r.top, r.right, r.bottom)
            except Exception:
                rect = (0, 0, 0, 0)
            res.append(Ctl(i.name, i.control_type, i.automation_id, i.class_name,
                           c.is_enabled(), rect, wrapper=c))
        return res


def s_find(snap, ctype=None, name=None, aid=None):
    for c in snap:
        if ctype and c.ctype != ctype:
            continue
        if aid is not None and c.aid != aid:
            continue
        if name is not None and c.name.lower() != name.lower():
            continue
        return c
    return None


def s_all(snap, ctype=None, name=None):
    return [c for c in snap if (not ctype or c.ctype == ctype)
            and (name is None or c.name.lower() == name.lower())]


def press(ctl) -> bool:
    """Press a control without the mouse; a click only as the very last resort."""
    if ctl is None:
        return False
    w = ctl.wrap()
    for how in ("invoke", "select", "toggle"):
        with contextlib.suppress(Exception):
            getattr(w, how)()
            return True
    with contextlib.suppress(Exception):
        w.click_input()
        return True
    return False


# ---- finding Ivanti's windows directly (no desktop-wide scan)
_EXE_CACHE = {}


def _exe_of_hwnd(hwnd):
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value not in _EXE_CACHE:
        _EXE_CACHE[pid.value] = _proc_name(pid.value).lower()
    return _EXE_CACHE[pid.value]


def _title(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def classic_windows():
    """[(hwnd, title)] of visible Pulse.exe top-level windows."""
    user32 = ctypes.windll.user32
    found = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            t = _title(hwnd)
            if t and _exe_of_hwnd(hwnd) == "pulse.exe":
                found.append((hwnd, t))
        return True

    user32.EnumWindows(proto(cb), 0)
    return found


def find_newux_hwnd():
    """The New-UX window. If it is minimized Windows suspends it and its controls vanish,
    so restore it first - without taking the keyboard."""
    user32 = ctypes.windll.user32
    h = user32.FindWindowW("ApplicationFrameWindow", MAIN_TITLE) or 0
    if h and user32.IsIconic(h):
        user32.ShowWindow(h, 4)                  # SW_SHOWNOACTIVATE
        time.sleep(0.8)                          # let the app wake up
    return h


def find_newux():
    h = find_newux_hwnd()
    return wrap_hwnd(h) if h else None


# ---- Classic helpers on a snapshot
def s_main_status(snap):
    for c in snap:
        if c.ctype == "Text" and c.aid == ID_STATUS:
            t = c.name.lower()
            if t in ("connected", "connecting", "disconnected", "waiting to connect"):
                return t
    return ""


def s_profile_row(snap, profile, names):
    """Buttons/status on the same row as `profile`'s name (by position)."""
    tops = sorted((c.rect[1], c.name) for c in snap if c.ctype == "Text" and c.name in names)
    mine = [t for t, n in tops if n == profile]
    if not mine:
        return None, ""
    top = mine[0]
    later = [t for t, n in tops if t > top + 4 and n != profile]
    bottom = later[0] if later else top + 70
    buttons, status = {}, ""
    for c in snap:
        if not (top - 4 <= c.center_y() < bottom):
            continue
        n = c.name.lower()
        if c.ctype == "Button" and n in ("connect", "disconnect", "cancel"):
            buttons.setdefault(n, c)
        elif c.ctype == "Text" and n in STATUS_WORDS and not status:
            status = n
    return buttons, status


# ------------------------------------------------------------- New-UX ---
# New-UX = a modern Windows app in ONE window (ApplicationFrameHost.exe). Prompts
# (Proceed, token, ...) appear in its right-hand panel. Controls have names, no ids.

def nx_details(snap):
    """(name, status) shown in the 'Connection Details' panel, or (None, None)."""
    texts = [c.name for c in snap if c.ctype == "Text"]
    if "Connection Details" not in texts:
        return None, None
    name = status = None
    for i, t in enumerate(texts):
        if t == "Name" and i + 1 < len(texts) and texts[i + 1] != "Name":
            name = texts[i + 1]
        if t.lower().startswith("status, "):
            status = t[8:].strip().lower()
    return name, status


def nx_open_details(hwnd, profile, names, step) -> bool:
    """Open `profile`'s details panel: its ⋮ menu → Connection Details."""
    snap = snapshot(hwnd)
    groups = [c for c in snap if c.ctype == "Group" and c.name.startswith("Connection Name ")]
    if profile:
        grp = next((g for g in groups if g.name == f"Connection Name {profile}"), None)
    else:
        if len(groups) > 1:
            raise StepFailed("several Ivanti connections - run  vpn profile  to pick one")
        grp = groups[0] if groups else None
    if not grp:
        raise StepFailed(f"can't find '{profile}' in the Ivanti list")
    l, t, r, b = grp.rect
    menu = next((c for c in snap if c.ctype == "Button" and c.name == "Connection Menu"
                 and l <= (c.rect[0] + c.rect[2]) // 2 <= r and t <= c.center_y() <= b), None)
    if not press(menu):
        return False
    for _ in range(15):                                     # wait for the menu (max ~1.5 s)
        time.sleep(0.1)
        item = next((c for c in snapshot(hwnd) if c.name == "Connection Details"
                     and c.ctype in ("Custom", "MenuItem")), None)
        if item:
            return press(item)
    return False


def nx_fill_token(hwnd, box, code, step) -> bool:
    """Put the code in the token PasswordBox. Direct fill first; typing only as a fallback."""
    with contextlib.suppress(Exception):
        box.wrap().iface_value.SetValue(code)
        return True
    step.note("Ivanti doesn't allow filling the token box directly - typing it", YELLOW)
    if GUARD:
        GUARD.paused = True
    try:
        wrap_hwnd(hwnd).set_focus()
        w = box.wrap()
        w.set_focus()
        w.type_keys("^a{BACKSPACE}" + code, with_spaces=False, set_foreground=True)
        return True
    except Exception:
        return False
    finally:
        if GUARD:
            time.sleep(0.2)
            GUARD.paused = False


def _connect_newux(step, profile, names, max_tries, secret, shown) -> str:
    tries, last_code, sent_at = 0, "", 0.0
    pressed_connect, busy_noted, box_missing_since = False, False, None
    last_open = 0.0
    restarts = 0
    t_start = last_progress = last_window_seen = time.time()
    end = time.time() + CONNECT_TIMEOUT

    def restart(reason):
        nonlocal restarts, pressed_connect, tries, sent_at, box_missing_since
        nonlocal last_progress, last_window_seen, end, busy_noted
        restarts += 1
        if restarts > MAX_RESTARTS:
            raise StepFailed(f"{reason} - still broken after {MAX_RESTARTS} Ivanti restarts")
        step.note(f"{reason} - restarting Ivanti ({restarts}/{MAX_RESTARTS})", YELLOW)
        start_pulse(step, restart=True)
        pressed_connect, busy_noted, tries, sent_at, box_missing_since = False, False, 0, 0.0, None
        last_progress = last_window_seen = time.time()
        end = max(end, time.time() + 120)

    while time.time() < end:
        if esc_pressed():
            raise KeyboardInterrupt
        adapter = tunnel_adapter()
        if adapter:
            return adapter              # New-UX stays as it is: minimized it gets suspended
        try:
            hwnd = find_newux_hwnd()
            if not hwnd:
                if not shown and time.time() - t_start > SHOW_IVANTI_AFTER:
                    subprocess.Popen([pulse_exe(), "-show"])
                    shown, last_window_seen = True, time.time()
                    step.update("opening the Ivanti window")
                elif time.time() - last_window_seen > NO_WINDOW_GRACE:
                    restart(f"no Ivanti window for {NO_WINDOW_GRACE}s")
                time.sleep(UI_POLL)
                continue
            last_window_seen = time.time()
            snap = snapshot(hwnd)
            texts = [c.name for c in snap if c.ctype == "Text"]
            low = " ".join(texts).lower()

            # ---- old session still open on the server
            if "session already running" in low:
                want = "Connect" if ON_EXISTING_SESSION == "replace" else "Cancel"
                if press(s_find(snap, "Button", want)):
                    step.note("an old session was still open on the server - "
                              + ("replaced it" if want == "Connect" else "kept it (Cancel)"))
                    last_progress = time.time()
                    time.sleep(1)
                    continue

            # ---- pre sign-in notice
            if "Pre Sign-In Notification" in texts:
                if press(s_find(snap, "Button", "Proceed")):
                    step.note("accepted pre sign-in notice (Proceed)")
                    step.update("waiting for token prompt")
                    last_progress = time.time()
                    time.sleep(0.6)
                continue

            # ---- sign-in panel (token)
            if "Sign In" in texts:
                box = next((c for c in snap if c.ctype == "Edit"
                            and c.name.lower().startswith("please enter your secondary token")), None)
                if not box:
                    box_missing_since = box_missing_since or time.time()
                    waited = time.time() - box_missing_since
                    step.update(f"token box missing · waiting {int(MISSING_BOX_GRACE - waited) + 1}s")
                    if waited > MISSING_BOX_GRACE:
                        press(s_find(snap, "Button", "Cancel"))
                        restart("token box didn't appear")
                    time.sleep(UI_POLL)
                    continue
                box_missing_since = None
                btn = s_find(snap, "Button", "Connect")
                checking = (sent_at and time.time() - sent_at < NEWUX_RESUBMIT_AFTER) or \
                    not box.enabled or (btn is not None and not btn.enabled and sent_at)
                if checking:
                    step.update("server is checking the token")
                    time.sleep(UI_POLL)
                    continue
                if tries >= max_tries:
                    raise StepFailed("token rejected - check secret / PC clock" if max_tries == 1
                                     else f"token rejected {max_tries}x - check secret / PC clock")
                code = fresh_code(secret, last_code, step)
                if not nx_fill_token(hwnd, box, code, step):
                    raise StepFailed("couldn't put the code into Ivanti's token box")
                for _ in range(15):                     # Connect enables once the box has text
                    btn = s_find(snapshot(hwnd), "Button", "Connect")
                    if btn and btn.enabled:
                        break
                    time.sleep(0.1)
                press(btn)
                tries, last_code, sent_at = tries + 1, code, time.time()
                STATS["tokens_sent"] += 1
                last_progress = time.time()
                step.note(f"sent token {code[:3]} {code[3:]}" + (f" (retry {tries})" if tries > 1 else ""))
                step.update("server is checking the token")
                time.sleep(1)
                continue

            # ---- details panel / list
            name, status = nx_details(snap)
            if name != profile and (profile or name is None):
                if time.time() - last_open > 3:          # don't hammer the menu
                    last_open = time.time()
                    step.update(f"opening {profile or 'connection'} details")
                    nx_open_details(hwnd, profile, names, step)
                time.sleep(UI_POLL)
                continue
            if status in ("connecting", "reconnecting", "disconnecting"):
                if not pressed_connect and not busy_noted:
                    step.note(f"Ivanti is already {status} {profile or 'the VPN'} by itself - just helping with prompts")
                    busy_noted = True
                step.update("Ivanti is checking compliance (Host Checker)" if "checking compliance" in low
                            else f"{profile + ' ' if profile else ''}{status}")
            elif status == "disconnected" and not pressed_connect:
                if press(s_find(snap, "Button", "Connect")):
                    pressed_connect = True
                    last_progress = time.time()
                    step.note(f"pressed Connect{f' on {profile}' if profile else ''}")
                    step.update("waiting for sign-in notice")
        except (StepFailed, KeyboardInterrupt):
            raise
        except Exception:
            pass                                        # UI changed mid-read - look again
        if (pressed_connect or busy_noted) and time.time() - last_progress > STALL_SECONDS:
            restart("Ivanti seems stuck")
            continue
        time.sleep(UI_POLL)
    raise StepFailed(f"not connected after {CONNECT_TIMEOUT}s")


def connect_ivanti(step: Step, profile=None, names=(), max_tries=None) -> str:
    guard = FocusGuard(step) if (FOCUS_GUARD and os.name == "nt") else None
    try:
        return _connect_ivanti(step, profile, names, max_tries)
    finally:
        if guard:
            guard.stop()


def _connect_ivanti(step: Step, profile=None, names=(), max_tries=None) -> str:
    max_tries = max_tries or MAX_TOKEN_TRIES
    secret = totp_secret() or ask_secret(step)

    step.update("loading UI automation")
    _iuia()
    ensure_pulse_service(step)
    shown = start_pulse(step, show=False)
    t_start = time.time()

    tries, last_code, pressed_connect = 0, "", False
    restarts, box_missing_since, ivanti_busy_noted, bg_noted = 0, None, False, False
    last_progress = time.time()
    last_window_seen = time.time()
    end = time.time() + CONNECT_TIMEOUT

    def restart(reason):
        nonlocal restarts, pressed_connect, tries, box_missing_since, last_window_seen, end
        nonlocal last_progress, ivanti_busy_noted, shown
        restarts += 1
        if restarts > MAX_RESTARTS:
            raise StepFailed(f"{reason} - still broken after {MAX_RESTARTS} Ivanti restarts")
        step.note(f"{reason} - restarting Ivanti ({restarts}/{MAX_RESTARTS})", YELLOW)
        start_pulse(step, restart=True)
        shown = True
        pressed_connect, tries, box_missing_since = False, 0, None
        last_progress, ivanti_busy_noted = time.time(), False
        last_window_seen = time.time()
        end = max(end, time.time() + 120)          # give the fresh start time to finish

    while time.time() < end:
        if esc_pressed():
            raise KeyboardInterrupt
        adapter = tunnel_adapter()
        if adapter:
            return adapter
        try:
            if IVANTI_UI != "classic" and (find_newux_hwnd() or IVANTI_UI == "newux"):
                step.note("Ivanti is in New-UX mode")
                return _connect_newux(step, profile, names, max_tries, secret, shown)
            wins = classic_windows()
            titles = [t for _, t in wins]
            if not shown and time.time() - t_start > SHOW_IVANTI_AFTER and \
                    not any(t == MAIN_TITLE or t.startswith(("Connect to:", "Error info")) for t in titles):
                subprocess.Popen([pulse_exe(), "-show"])        # nothing happening on its own
                shown = True
                last_window_seen = time.time()
                step.update("opening the Ivanti window")
                time.sleep(UI_POLL)
                continue
            if wins:
                last_window_seen = time.time()
            elif time.time() - last_window_seen > NO_WINDOW_GRACE:
                restart(f"no Ivanti window for {NO_WINDOW_GRACE}s")
                continue
            acted = False
            for hwnd, title in wins:
                if not title == MAIN_TITLE and not title.startswith(("Connect to:", "Error info")):
                    continue
                snap = snapshot(hwnd)

                if title == MAIN_TITLE:
                    if profile and len(names) > 1:
                        row, st = s_profile_row(snap, profile, names)
                        if row is None:
                            if pressed_connect:   # e.g. window minimized - just wait for the pop-ups
                                continue
                            raise StepFailed(f"can't find '{profile}' in the Ivanti list")
                        btn = row.get("connect")
                    else:
                        st = s_main_status(snap)
                        btn = s_find(snap, "Button", "Connect", ID_MAIN_CONNECT)
                        if len(s_all(snap, "Button", "connect")) > 1:  # several rows, list unknown
                            raise StepFailed("several Ivanti connections - run  vpn profile  to pick one")
                    if st == "connected":
                        return tunnel_adapter() or "connected"
                    if st in ("connecting", "reconnecting"):
                        if not pressed_connect and not ivanti_busy_noted:
                            step.note(f"Ivanti is already reconnecting {profile or 'the VPN'} by itself - just helping with prompts")
                            ivanti_busy_noted = True
                        step.update(f"{profile + ' ' if profile else ''}{st}")
                    elif st in ("disconnected", "waiting to connect", "") and not pressed_connect and btn:
                        press(btn)
                        pressed_connect = acted = True
                        step.note(f"pressed Connect{f' on {profile}' if profile else ''}")
                        last_progress = time.time()
                        if not FOCUS_GUARD:
                            to_background(hwnd)
                        step.update("waiting for sign-in notice")
                    elif st:
                        step.update(st)
                    continue

                if not FOCUS_GUARD and to_background(hwnd) and not bg_noted:
                    step.note("Ivanti grabbed the keyboard - gave it back to your app")
                    bg_noted = True

                if title.startswith("Error info"):
                    msg = next((c.name for c in snap if c.ctype == "Text" and "error" in c.name.lower()),
                               "connection error")
                    press(s_find(snap, "Button", "Close"))
                    raise StepFailed(f"Ivanti: {msg}")

                all_text = " ".join(c.name for c in snap).lower()
                # "You have a session already running" - old session still open on the server
                if "session already running" in all_text:
                    want = "connect" if ON_EXISTING_SESSION == "replace" else "cancel"
                    if press(s_find(snap, "Button", want)):
                        if want == "connect":
                            step.note("an old session was still open on the server - replaced it")
                            last_progress = time.time()
                            step.update("starting a fresh session")
                        else:
                            step.note("an old session was still open - kept it (Cancel)")
                        acted = True
                        continue

                other = title[len("Connect to:"):].strip()
                if profile and other not in ("", profile):
                    press(s_find(snap, "Button", "Cancel") or s_find(snap, "Button", "Decline"))
                    step.note(f"closed a sign-in window for '{other}' - not ours, nothing entered", YELLOW)
                    continue

                btn = s_find(snap, "Button", "Proceed", ID_PROCEED)
                if btn:
                    press(btn)
                    step.note("accepted pre sign-in notice (Proceed)")
                    last_progress = time.time()
                    step.update("waiting for token prompt")
                    acted = True
                    continue

                box = s_find(snap, "Edit", aid=ID_TOKEN_BOX)
                if not box:
                    # known Ivanti glitch: credentials window without the token box
                    if "provide the following credentials" in all_text:
                        box_missing_since = box_missing_since or time.time()
                        waited = time.time() - box_missing_since
                        step.update(f"token box missing · waiting {int(MISSING_BOX_GRACE - waited) + 1}s")
                        if waited > MISSING_BOX_GRACE:
                            press(s_find(snap, "Button", "Cancel"))
                            restart("token box didn't appear")
                            break
                    continue
                box_missing_since = None
                box_w = box.wrap()
                try:
                    val = (box_w.get_value() or "").strip()
                except Exception:
                    val = ""
                if not box.enabled or (val and val == last_code):
                    step.update("server is checking the token")   # greyed out / holds our code
                    continue
                if val:
                    step.note("something was typed into the token box - replacing it", YELLOW)
                if tries >= max_tries:
                    raise StepFailed("token rejected - check secret / PC clock" if max_tries == 1
                                     else f"token rejected {max_tries}x - check secret / PC clock")
                code = fresh_code(secret, last_code, step)
                box_w.set_edit_text(code)           # replaces whatever is in the box
                btn = None
                for _ in range(15):                 # Connect enables once the box has text
                    btn = s_find(snapshot(hwnd), "Button", aid=ID_TOKEN_CONNECT)
                    if btn and btn.enabled:
                        break
                    time.sleep(0.1)
                if btn:
                    press(btn)
                else:
                    box_w.type_keys("{ENTER}")      # last resort - needs focus
                tries, last_code = tries + 1, code
                STATS["tokens_sent"] += 1
                last_progress = time.time()
                step.note(f"sent token {code[:3]} {code[3:]}" + (f" (retry {tries})" if tries > 1 else ""))
                step.update("server is checking the token")
                acted = True
            if acted:
                time.sleep(0.5)                     # give Ivanti a moment to react
                continue
        except (StepFailed, KeyboardInterrupt):
            raise
        except Exception:
            pass   # a window closed/changed mid-action - just look again
        if (pressed_connect or ivanti_busy_noted) and time.time() - last_progress > STALL_SECONDS:
            titles = ", ".join(sorted({t for _, t in classic_windows() if t != MAIN_TITLE})) or "none"
            step.note(f"no progress for {STALL_SECONDS}s (open Ivanti windows: {titles})", YELLOW)
            restart("Ivanti seems stuck")
            continue
        time.sleep(UI_POLL)
    raise StepFailed(f"not connected after {CONNECT_TIMEOUT}s")


def minimize_ivanti():
    with contextlib.suppress(Exception):
        Application = _uia()
        for w in pulse_windows(Application):
            if w.window_text() == MAIN_TITLE:
                w.minimize()


# ================================================================= steps ===
def step_vpn(max_tries=None, offline_wait=None):
    offline_wait = OFFLINE_WAIT if offline_wait is None else offline_wait
    adapter = tunnel_adapter()
    if adapter:
        s = Step("Ivanti", "status", "Checking")
        s.ok(f"Already connected · {adapter}")
        return True
    s = Step("Ivanti", "connect", "Tunneling")
    try:
        profile, names = pick_profile(s)
        if profile:
            s.arg = f"connect · {profile}"
        host = vpn_server_host(profile)
        s.update(f"checking {host or 'internet'}")
        ok, why = reach_check(host)
        if not ok:
            s.note(f"{why} - waiting up to {offline_wait}s before trying", YELLOW)
            end = time.time() + offline_wait
            while not ok and time.time() < end:
                s.update(f"{why} · {int(end - time.time()) + 1}s")
                if esc_pressed():
                    raise KeyboardInterrupt
                time.sleep(2)
                ok, why = reach_check(host)
            if not ok:
                raise StepFailed(f"{why} - didn't try to connect")
            s.note("network is back")
        adapter = connect_ivanti(s, profile, names, max_tries)
    except StepFailed as e:
        s.fail(str(e))
        return False
    if MINIMIZE_IVANTI:
        minimize_ivanti()
    s.note("connected, letting Ivanti settle its routes")
    for left in range(VPN_SETTLE_SECONDS, 0, -1):
        s.update(f"settling {left}s")
        time.sleep(1)
    s.ok(f"Connected · {adapter}")
    return True


def pick_interface(s: Step, prefer=None):
    ifs = internet_interfaces()
    if not ifs:
        raise StepFailed("No interface with a default gateway (is Wi-Fi connected?)")
    if len(ifs) == 1:
        return ifs[0]
    if prefer is not None:
        same = next((i for i in ifs if i.index == prefer.index), None)
        if same:
            return same
        wifi = next((i for i in ifs if i.wireless), None)
        return wifi or ifs[0]          # unattended: never block on a menu

    wifi = next((i for i in ifs if i.wireless), None)
    if APP_MODE:
        return wifi or ifs[0]
    if wifi:
        if not msvcrt:
            return wifi
        end = time.time() + COUNTDOWN_SECONDS
        while time.time() < end:
            s.update(f"using {wifi.alias} in {int(end - time.time()) + 1}s · any key to choose")
            if key_pressed():
                break
            time.sleep(0.1)
        else:
            return wifi

    s.pause()
    try:
        default = ifs.index(wifi) if wifi else 0
        i = choose("Which interface carries the internet?", [str(n) for n in ifs], default)
    finally:
        s.resume()
    return ifs[i]


def step_routes(prefer=None, why=None):
    s = Step("Routes", "split-tunnel", "Routing")
    try:
        if why:
            s.note(why)
        s.update("reading route table")
        nif = pick_interface(s, prefer)
        s.arg = f"{nif.alias} · {nif.gateway}"
        want, to_delete, to_add = plan(nif, forward_table())
        if not to_delete and not to_add:
            s.ok(f"{len(want)} routes via {nif.short()} · already in place")
            return nif
        s.update(f"removing {len(to_delete)} · adding {len(to_add)}")
        fails = apply_api(nif, to_delete, to_add)
        if fails:
            s.note(f"Windows refused {len(fails)} change(s) (code {fails[0]}) - using route.exe", YELLOW)
            s.update("route.exe fallback")
            bad = apply_route_exe(nif)
            if bad:
                raise StepFailed(f"{bad} routes failed to add")
        parts = [f"{len(to_add)} added"] + ([f"{len(to_delete)} old removed"] if to_delete else [])
        s.ok(f"{len(want)} routes via {nif.short()} · " + ", ".join(parts))
        return nif
    except StepFailed as e:
        s.fail(str(e))
    except Exception as e:
        s.fail(f"{type(e).__name__}: {e}")
    return None


def step_check(nif: NetIf):
    host = CHECK_TARGETS[0][0]
    s = Step("Internet", host, "Pinging")
    via = best_if_for(host)
    if nif and via is not None and via != nif.index:
        s.warn(f"{host} still goes via {if_alias(via) or via}, not {nif.alias}")
        return False
    for h, port in CHECK_TARGETS:
        s.update(f"{h}:{port}")
        ms = tcp_ms(h, port)
        if ms is not None:
            s.ok(f"Reachable via {nif.alias if nif else '?'} · {ms:.0f} ms")
            return True
    s.fail("No answer from " + ", ".join(h for h, _ in CHECK_TARGETS))
    return False


def disconnect_ivanti(step: Step, profile=None, names=()) -> bool:
    """Press Disconnect on OUR connection (Classic row or New-UX details panel)."""
    if not tunnel_adapter():
        return True
    _iuia()
    shown = pressed = False
    end = time.time() + 45
    while time.time() < end:
        if not tunnel_adapter():
            return True
        if esc_pressed():
            raise KeyboardInterrupt
        try:
            h = find_newux_hwnd()
            if h:
                snap = snapshot(h)
                name, _ = nx_details(snap)
                if name != profile and (profile or name is None):
                    nx_open_details(h, profile, names, step)
                    time.sleep(UI_POLL)
                    continue
                btn = s_find(snap, "Button", "Disconnect")
            else:
                main = [hw for hw, t in classic_windows() if t == MAIN_TITLE]
                if not main:
                    if not shown:
                        subprocess.Popen([pulse_exe(), "-show"])
                        shown = True
                        step.update("opening the Ivanti window")
                    time.sleep(UI_POLL)
                    continue
                snap = snapshot(main[0])
                if profile and len(names) > 1:
                    row, _ = s_profile_row(snap, profile, names)
                    btn = (row or {}).get("disconnect")
                else:
                    btn = s_find(snap, "Button", "Disconnect")
            if btn and not pressed and press(btn):
                pressed = True
                step.note(f"pressed Disconnect{f' on {profile}' if profile else ''}")
                step.update("waiting for the tunnel to close")
        except (StepFailed, KeyboardInterrupt):
            raise
        except Exception:
            pass
        time.sleep(UI_POLL)
    return not tunnel_adapter()


def step_disconnect():
    s = Step("Ivanti", "disconnect", "Disconnecting")
    try:
        profs = ivanti_profiles()
        names = [n for n, _ in profs]
        saved = load_settings().get("profile")
        profile = saved if saved in names else (names[0] if len(names) == 1 else saved)
        ok = disconnect_ivanti(s, profile, names)
    except StepFailed as e:
        s.fail(str(e))
        return False
    if ok:
        s.ok("Disconnected")
        return True
    s.fail("still connected - disconnect it in Ivanti")
    return False


def step_remove_routes():
    s = Step("Routes", "remove", "Cleaning")
    try:
        rows = tool_routes(forward_table())
        if not rows:
            s.ok("No tool routes present")
            return True
        s.update(f"removing {len(rows)}")
        fails = [rc for rc in (iphlpapi.DeleteIpForwardEntry(ctypes.byref(r)) for r in rows) if rc]
        if fails:
            s.note("Windows refused some deletes - using route.exe", YELLOW)
            for c in {str(n) for n in wanted_routes()} | set(LEGACY_ROUTES):
                net = ipaddress.ip_network(c)
                _route_exe(["delete", str(net.network_address), "mask", str(net.netmask)])
        s.ok(f"{len(rows)} routes removed - internet goes through the VPN")
        return True
    except Exception as e:
        s.fail(str(e))
        return False


def current_nif():
    """The internet interface to route through, without asking."""
    ifs = internet_interfaces()
    if not ifs:
        return None
    return next((i for i in ifs if i.wireless), None) or ifs[0]


# ==================================================================== app ===
# The window + tray app. Same engine as the terminal: steps report into AppModel (the
# same rows / events / activity the terminal's live screen shows) and Tk draws it.

class AppModel:
    """Drop-in for Dash: Step / say / prompt_line write here; the window reads it."""

    def __init__(self):
        self.rows = {}
        self.events = deque(maxlen=300)
        self.act = None
        self.idle = ""
        self.bottom = None
        self.paused = False
        self.version = 0
        self.notify = None                       # set by the app: (text, color) -> toast

    def _bump(self):
        self.version += 1

    def set_row(self, label, color, text):
        self.rows[label] = (color, text)
        self._bump()

    def event(self, text, color=GREY):
        self.events.append((time.strftime("%H:%M:%S"), text, color))
        log(text)
        self._bump()
        if self.notify and (color in (YELLOW, RED) or text.startswith("Back online")):
            with contextlib.suppress(Exception):
                self.notify(text, color)

    # Dash interface the engine calls; nothing to draw here
    def pause(self):
        pass

    def resume(self):
        pass

    def redraw(self):
        pass

    def render(self):
        pass

    def stop(self):
        pass


def app_icon_image(size=64, dot=None):
    """The bolt icon drawn with Pillow (tray + window), optional status dot."""
    from PIL import Image, ImageDraw
    k = 4                                        # draw big, scale down = smooth edges
    S = size * k
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, S - 1, S - 1), radius=int(S * 0.22), fill="#FFC83D")
    pts = [(292, 92), (150, 290), (246, 290), (214, 420), (362, 214), (266, 214)]
    d.polygon([(x / 512 * S, y / 512 * S) for x, y in pts], fill="#22252B")
    if dot:
        r = S * 0.2
        cx = cy = S - r - S * 0.02
        d.ellipse((cx - r - S * 0.05, cy - r - S * 0.05, cx + r + S * 0.05, cy + r + S * 0.05), fill="#1b1b1f")
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=dot)
    return img.resize((size, size), Image.LANCZOS)


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


class VpnApp:
    BG, CARD, LINE, LOG = "#1b1b1f", "#232328", "#2f2f36", "#161619"
    TXT, DIM, MUTED = "#ececf1", "#a1a1aa", "#6e6e78"
    YEL, YEL_TXT = "#FFC83D", "#22252B"
    C_OK, C_WARN, C_OFF, C_BAD = "#4CC38A", "#F5B342", "#6e6e78", "#F26D6D"

    def __init__(self, autostart=False):
        import queue
        import tkinter as tk
        self.tk = tk
        global DASH, APP_UI
        self.model = AppModel()
        self.model.notify = self._notify
        DASH, APP_UI = self.model, self             # steps report here from the very start
        self.jobs = queue.Queue()                # work for the engine thread
        self.ui = queue.Queue()                  # callables to run on the Tk thread
        self.op = None                           # current engine job name
        self.watch_stop = threading.Event()
        self.connected = bool(tunnel_adapter())
        self.up_since = time.time() if self.connected else None
        self.reconnects = 0
        self.tray = None
        self.hidden_note = False
        self.tick = 0
        st = load_settings()
        self.watch_on = bool(st.get("watch", True))
        self.profiles = [n for n, _ in ivanti_profiles()]
        self.profile = st.get("profile") if st.get("profile") in self.profiles else \
            (self.profiles[0] if self.profiles else (st.get("profile") or "VPN"))
        self._build()
        self._start_tray()
        threading.Thread(target=self._engine, daemon=True).start()
        self.root.after(150, self._refresh)
        self.model.event(f"VPN Tool v{TOOL_VERSION} started", GREY)
        if autostart:
            self.root.withdraw()
            self.run("connect")
        else:
            self.run("status")
            self.root.after(800, self._offer_install)
        background_update_check()

    # ------------------------------------------------------------- building
    def _build(self):
        tk = self.tk
        r = self.root = tk.Tk()
        r.title("VPN Tool")
        r.configure(bg=self.BG)
        r.resizable(True, True)
        self.scale = r.winfo_fpixels("1i") / 96
        with contextlib.suppress(Exception):
            from PIL import ImageTk
            self._icon_img = ImageTk.PhotoImage(app_icon_image(64))
            r.iconphoto(True, self._icon_img)
        r.protocol("WM_DELETE_WINDOW", self.hide)
        F = "Segoe UI"
        self.f_title = (F, 15, "bold")
        self.f_body = (F, 10)
        self.f_small = (F, 9)
        self.f_bold = (F, 10, "bold")
        self.f_mono = ("Cascadia Mono", 9) if "Cascadia Mono" in self._fonts() else ("Consolas", 9)

        outer = tk.Frame(r, bg=self.BG, padx=self.S(18), pady=self.S(18))
        outer.pack(fill="both", expand=True)

        # --- hero card
        hero = self._card(outer)
        top = tk.Frame(hero, bg=self.CARD)
        top.pack(fill="x")
        self.badge = tk.Canvas(top, width=self.S(52), height=self.S(52), bg=self.CARD, highlightthickness=0)
        self.badge.pack(side="left")
        txt = tk.Frame(top, bg=self.CARD)
        txt.pack(side="left", padx=(self.S(14), 0), fill="x", expand=True)
        line = tk.Frame(txt, bg=self.CARD)
        line.pack(anchor="w")
        self.hero_dot = tk.Canvas(line, width=self.S(10), height=self.S(10), bg=self.CARD, highlightthickness=0)
        self.hero_dot.pack(side="left", padx=(0, self.S(8)))
        self.hero_title = tk.Label(line, text="", font=self.f_title, bg=self.CARD, fg=self.TXT)
        self.hero_title.pack(side="left")
        self.hero_sub = tk.Label(txt, text="", font=self.f_small, bg=self.CARD, fg=self.DIM,
                                 anchor="w", justify="left", wraplength=self.S(290))
        self.hero_sub.pack(anchor="w", pady=(self.S(2), 0))
        btns = tk.Frame(hero, bg=self.CARD)
        btns.pack(fill="x", pady=(self.S(16), 0))
        self.primary = tk.Label(btns, text="Connect", font=(F, 11, "bold"), cursor="hand2",
                                pady=self.S(10), bg=self.YEL, fg=self.YEL_TXT)
        self.primary.pack(side="left", fill="x", expand=True)
        self.primary.bind("<Button-1>", lambda e: self.on_primary())
        self.prof_btn = tk.Label(btns, text=f"{self.profile}  ▾", font=self.f_body, cursor="hand2",
                                 bg=self.BG, fg=self.TXT, padx=self.S(14), pady=self.S(10),
                                 highlightthickness=1, highlightbackground=self.LINE)
        self.prof_btn.pack(side="left", padx=(self.S(10), 0))
        self.prof_btn.bind("<Button-1>", self._pick_profile)

        # --- status rows
        rows = self._card(outer, pady=self.S(6))
        self.row_w = {}
        for i, label in enumerate(("VPN", "Routes", "Internet", "Watch")):
            fr = tk.Frame(rows, bg=self.CARD)
            fr.pack(fill="x", pady=self.S(7))
            tk.Label(fr, text=label, width=9, anchor="w", font=self.f_small, bg=self.CARD,
                     fg=self.MUTED).pack(side="left")
            dot = tk.Canvas(fr, width=self.S(10), height=self.S(10), bg=self.CARD, highlightthickness=0)
            dot.pack(side="left", padx=(0, self.S(10)))
            t = tk.Label(fr, text="…", font=self.f_body, bg=self.CARD, fg=self.TXT, anchor="w",
                         justify="left", wraplength=self.S(290))
            t.pack(side="left", fill="x", expand=True)
            self.row_w[label] = (dot, t)
            if i < 3:
                tk.Frame(rows, bg=self.LINE, height=1).pack(fill="x")

        # --- switches
        sw = self._card(outer, pady=self.S(4))
        self.sw_watch = self._switch(sw, "Auto-reconnect",
                                     "Reconnect and restore routes when the VPN drops", self.on_watch_toggle)
        tk.Frame(sw, bg=self.LINE, height=1).pack(fill="x")
        self.sw_start = self._switch(sw, "Start with Windows",
                                     "Sits in the tray and connects when you sign in", self.on_startup_toggle)

        # --- recent
        head = tk.Frame(outer, bg=self.BG)
        head.pack(fill="x", pady=(self.S(4), self.S(6)))
        tk.Label(head, text="Recent", font=self.f_bold, bg=self.BG, fg=self.TXT).pack(side="left")
        lk = tk.Label(head, text="Open log", font=self.f_small, bg=self.BG, fg=self.YEL, cursor="hand2")
        lk.pack(side="right")
        lk.bind("<Button-1>", lambda e: self.open_log())
        box = tk.Frame(outer, bg=self.LOG, highlightthickness=1, highlightbackground="#26262b")
        box.pack(fill="both", expand=True)
        self.log_text = tk.Text(box, height=7, width=52, bg=self.LOG, fg="#c9c9d1", bd=0,
                                font=self.f_mono, padx=self.S(12), pady=self.S(8), wrap="word",
                                highlightthickness=0, cursor="arrow")
        self.log_text.pack(fill="both", expand=True)
        for name, col in (("ok", self.C_OK), ("warn", self.C_WARN), ("bad", self.C_BAD),
                          ("off", self.C_OFF), ("time", self.MUTED)):
            self.log_text.tag_configure(name, foreground=col)
        self.log_text.configure(state="disabled")
        self._log_version = -1

        # --- activity + footer
        self.activity = tk.Label(outer, text="", font=self.f_small, bg=self.BG, fg=self.YEL, anchor="w")
        self.activity.pack(fill="x", pady=(self.S(10), 0))
        foot = tk.Frame(r, bg=self.BG, padx=self.S(18), pady=self.S(10))
        foot.pack(fill="x")
        tk.Frame(r, bg="#26262b", height=1).place(relx=0, rely=1.0, y=-self.S(38), relwidth=1)
        self.foot_ver = tk.Label(foot, text=f"v{TOOL_VERSION}", font=self.f_small, bg=self.BG, fg=self.MUTED)
        self.foot_ver.pack(side="left")
        up = tk.Label(foot, text="Check for updates", font=self.f_small, bg=self.BG, fg=self.DIM, cursor="hand2")
        up.pack(side="right")
        up.bind("<Button-1>", lambda e: self.run("update"))
        self.root.update_idletasks()
        self.root.minsize(self.root.winfo_reqwidth(), self.root.winfo_reqheight())
        self._dark_titlebar()
        self._set_switch(self.sw_watch, self.watch_on)
        self._set_switch(self.sw_start, False)
        threading.Thread(target=lambda: self.ui.put(
            lambda on=startup_task_exists(): self._set_switch(self.sw_start, on)), daemon=True).start()

    def S(self, px):
        return int(round(px * self.scale))

    def _fonts(self):
        with contextlib.suppress(Exception):
            from tkinter import font
            return set(font.families())
        return set()

    def _card(self, parent, pady=None):
        tk = self.tk
        c = tk.Frame(parent, bg=self.CARD, highlightthickness=1, highlightbackground=self.LINE,
                     padx=self.S(16), pady=pady if pady is not None else self.S(16))
        c.pack(fill="x", pady=(0, self.S(14)))
        return c

    def _switch(self, parent, title, hint, command):
        tk = self.tk
        fr = tk.Frame(parent, bg=self.CARD)
        fr.pack(fill="x", pady=self.S(10))
        tx = tk.Frame(fr, bg=self.CARD)
        tx.pack(side="left", fill="x", expand=True)
        tk.Label(tx, text=title, font=(self.f_body[0], 10, "bold"), bg=self.CARD, fg=self.TXT,
                 anchor="w").pack(anchor="w")
        tk.Label(tx, text=hint, font=self.f_small, bg=self.CARD, fg=self.MUTED, anchor="w").pack(anchor="w")
        cv = tk.Canvas(fr, width=self.S(44), height=self.S(24), bg=self.CARD, highlightthickness=0,
                       cursor="hand2")
        cv.pack(side="right")
        cv.bind("<Button-1>", lambda e: command())
        return cv

    def _set_switch(self, cv, on):
        cv.delete("all")
        w, h = self.S(44), self.S(24)
        col = self.YEL if on else "#3a3a42"
        cv.create_oval(0, 0, h, h, fill=col, outline=col)
        cv.create_oval(w - h, 0, w, h, fill=col, outline=col)
        cv.create_rectangle(h / 2, 0, w - h / 2, h, fill=col, outline=col)
        k = self.S(3)
        x = w - h + k if on else k
        cv.create_oval(x, k, x + h - 2 * k, h - k, fill="#ffffff", outline="#ffffff")

    def _dark_titlebar(self):
        with contextlib.suppress(Exception):
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))

    def _draw_badge(self, bg, fg):
        cv = self.badge
        cv.delete("all")
        s = self.S(52)
        r = self.S(14)
        for x0, y0 in ((0, 0), (s - 2 * r, 0), (0, s - 2 * r), (s - 2 * r, s - 2 * r)):
            cv.create_oval(x0, y0, x0 + 2 * r, y0 + 2 * r, fill=bg, outline=bg)
        cv.create_rectangle(r, 0, s - r, s, fill=bg, outline=bg)
        cv.create_rectangle(0, r, s, s - r, fill=bg, outline=bg)
        pts = [(292, 92), (150, 290), (246, 290), (214, 420), (362, 214), (266, 214)]
        k = s / 512 * 0.62
        off = s * 0.19
        cv.create_polygon(*[c for x, y in pts for c in (off + x * k, off + y * k)], fill=fg, outline=fg)

    @staticmethod
    def _dot(cv, color):
        cv.delete("all")
        w = int(cv["width"])
        cv.create_oval(1, 1, w - 1, w - 1, fill=color, outline=color)

    # ------------------------------------------------------------- tray
    def _start_tray(self):
        try:
            import pystray
        except Exception:
            return
        item = pystray.MenuItem
        self._tray_state = None
        menu = pystray.Menu(
            item(lambda i: self._status_line(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            item(lambda i: self._primary_label(), lambda i, it: self.ui.put(self.on_primary)),
            item("Auto-reconnect", lambda i, it: self.ui.put(self.on_watch_toggle),
                 checked=lambda i: self.watch_on),
            item("Remove internet routes", lambda i, it: self.ui.put(lambda: self.run("routes_off"))),
            pystray.Menu.SEPARATOR,
            item("Open VPN Tool", lambda i, it: self.ui.put(self.show), default=True),
            item("Check for updates", lambda i, it: self.ui.put(lambda: self.run("update"))),
            item("Quit", lambda i, it: self.ui.put(self.quit)),
        )
        self.tray = pystray.Icon("VPNTool", app_icon_image(64, self.C_OFF), "VPN Tool", menu)
        self.tray.run_detached()

    def _notify(self, text, color):
        if self.tray:
            title = {YELLOW: "VPN Tool", RED: "VPN Tool - problem"}.get(color, "VPN Tool")
            self.tray.notify(text, title)

    def _status_line(self):
        return f"{self.profile} · {self._state()[0]}"

    # ------------------------------------------------------------- state
    def _state(self):
        """(title, color, subtitle) for the hero card and the tray."""
        act = self.model.act
        if self.op in ("connect", "watch") and act:
            d = act.get("detail") or act.get("verb", "")
            el = int(time.perf_counter() - act["t0"])
            return "Connecting…", self.C_WARN, f"{d} · {el}s"
        if self.op == "disconnect":
            return "Disconnecting…", self.C_WARN, (act or {}).get("detail", "")
        if self.op == "routes_off":
            return "Removing routes…", self.C_WARN, ""
        if self.op == "update":
            return "Updating…", self.C_WARN, (act or {}).get("detail", "")
        if self.connected:
            up = fmt_dur(time.time() - (self.up_since or time.time()))
            extra = " · watching" if self.op == "watch" else ""
            rc = f" · {self.reconnects} reconnect{'s' if self.reconnects != 1 else ''}" if self.reconnects else ""
            return "Connected", self.C_OK, f"{self.profile} · up {up}{rc}{extra}"
        if self.op == "watch":
            return "Waiting", self.C_WARN, f"{self.profile} · will reconnect when possible"
        return "Disconnected", self.C_OFF, f"{self.profile} · ready to connect"

    def _primary_label(self):
        if self.op in ("connect", "disconnect", "routes_off", "update") or \
                (self.op == "watch" and self.model.act):
            return "Cancel"
        return "Disconnect" if self.connected else "Connect"

    # ------------------------------------------------------------- refresh
    def _refresh(self):
        while not self.ui.empty():
            with contextlib.suppress(Exception):
                self.ui.get_nowait()()
        self.tick += 1
        self.reconnects = sum(1 for _, t, _c in self.model.events if t.startswith("Back online"))
        if self.tick % 6 == 0:
            was = self.connected
            self.connected = bool(tunnel_adapter())
            if self.connected and not was:
                self.up_since = time.time()
        title, color, sub = self._state()
        self.hero_title.configure(text=title)
        self.hero_sub.configure(text=sub)
        self._dot(self.hero_dot, color)
        if color == self.C_OK:
            self._draw_badge(self.YEL, self.YEL_TXT)
        elif color == self.C_WARN:
            self._draw_badge("#3a3220", self.YEL)
        else:
            self._draw_badge("#2a2a30", "#8b8b95")
        lab = self._primary_label()
        yellow = lab == "Connect"
        self.primary.configure(text=lab, bg=self.YEL if yellow else self.LINE,
                               fg=self.YEL_TXT if yellow else self.TXT)
        colors = {GREEN: self.C_OK, YELLOW: self.C_WARN, RED: self.C_BAD, GREY: self.C_OFF}
        for label, (dot, t) in self.row_w.items():
            c, text = self.model.rows.get(label, (GREY, "…"))
            self._dot(dot, colors.get(c, self.C_OFF))
            t.configure(text=ANSI_RE.sub("", str(text)))
        if self._log_version != self.model.version:
            self._log_version = self.model.version
            tag = {GREEN: "ok", YELLOW: "warn", RED: "bad"}
            lt = self.log_text
            lt.configure(state="normal")
            lt.delete("1.0", "end")
            for t, text, c in list(self.model.events)[-60:]:
                lt.insert("end", t + "  ", "time")
                lt.insert("end", "● ", tag.get(c, "off"))
                lt.insert("end", ANSI_RE.sub("", text) + "\n")
            lt.see("end")
            lt.configure(state="disabled")
        act = self.model.act
        if act:
            g = "◐◓◑◒"[self.tick % 4]
            d = act.get("detail") or ""
            self.activity.configure(text=f"{g}  {act['verb']}…  {d}", fg=self.YEL)
        elif self.op == "watch":
            self.activity.configure(text=f"Watching · checks every {WATCH_INTERVAL}s", fg=self.MUTED)
        else:
            self.activity.configure(text="")
        if self.tray:
            st = (title, color, lab)
            if st != self._tray_state:
                self._tray_state = st
                with contextlib.suppress(Exception):
                    self.tray.icon = app_icon_image(64, color)
                    self.tray.title = f"VPN Tool · {title}"
                    self.tray.update_menu()
        self.root.after(150, self._refresh)

    # ------------------------------------------------------------- actions
    def run(self, op):
        if self.op == "watch" and op != "watch":
            self.watch_stop.set()                # finish watching first, then do this
        self.jobs.put(op)

    def on_primary(self):
        lab = self._primary_label()
        if lab == "Cancel":
            CANCEL.set()
            if self.op == "watch":
                self.watch_stop.set()
        elif lab == "Disconnect":
            self.run("disconnect")
        else:
            self.run("connect")

    def on_profile(self, value):
        self.profile = value
        save_settings(profile=value)
        self.prof_btn.configure(text=f"{value}  ▾")

    def _pick_profile(self, _e=None):
        m = self.tk.Menu(self.root, tearoff=0, bg=self.CARD, fg=self.TXT, activebackground=self.LINE,
                         activeforeground=self.TXT, font=self.f_body, bd=0)
        for n in (self.profiles or [self.profile]):
            m.add_command(label=("✓  " if n == self.profile else "     ") + n,
                          command=lambda n=n: self.on_profile(n))
        x = self.prof_btn.winfo_rootx()
        y = self.prof_btn.winfo_rooty() + self.prof_btn.winfo_height()
        m.tk_popup(x, y)

    def on_watch_toggle(self):
        self.watch_on = not self.watch_on
        save_settings(watch=self.watch_on)
        self._set_switch(self.sw_watch, self.watch_on)
        if self.watch_on and self.connected and self.op is None:
            self.run("watch")
        elif not self.watch_on:
            self.watch_stop.set()
        if self.tray:
            with contextlib.suppress(Exception):
                self.tray.update_menu()

    def on_startup_toggle(self):
        on = not startup_task_exists()
        ok = set_startup_task(on)
        self._set_switch(self.sw_start, startup_task_exists())
        self.model.event(("Starts with Windows" if on else "Won't start with Windows") if ok
                         else "Couldn't change the Windows start-up task", GREEN if ok else RED)

    def open_log(self):
        with contextlib.suppress(Exception):
            os.startfile(LOG_FILE)

    def show(self):
        self.root.deiconify()
        self.root.lift()
        with contextlib.suppress(Exception):
            self.root.focus_force()

    def hide(self):
        if not self.tray:                        # no tray icon available: closing = quit
            self.quit()
            return
        self.root.withdraw()
        if not self.hidden_note:
            self.hidden_note = True
            self._notify("Still running in the tray - right-click the bolt for options.", GREY)

    def quit(self):
        self.watch_stop.set()
        CANCEL.set()
        if self.tray:
            with contextlib.suppress(Exception):
                self.tray.stop()
        with contextlib.suppress(Exception):
            self.root.destroy()
        os._exit(0)

    def ask_secret(self):
        """Called from the engine thread: ask on the Tk thread, wait for the answer."""
        done, box = threading.Event(), {}

        def ask():
            from tkinter import simpledialog
            import pyotp
            self.show()
            for _ in range(3):
                v = simpledialog.askstring(
                    "VPN Tool - first run",
                    "Paste your TOTP secret (the text after 'secret=' in the\n"
                    "authenticator backup). It's saved in Windows Credential Manager.",
                    show="*", parent=self.root)
                if v is None:
                    break
                v = v.replace(" ", "").strip()
                try:
                    pyotp.TOTP(v).now()
                    box["v"] = v
                    break
                except Exception:
                    from tkinter import messagebox
                    messagebox.showerror("VPN Tool", "That isn't a valid base32 secret - try again.",
                                         parent=self.root)
            done.set()
        self.ui.put(ask)
        done.wait()
        return box.get("v")

    def _offer_install(self):
        if not APP_BUILD or load_settings().get("app_install_offered"):
            return
        target = app_install_dir()
        if os.path.dirname(os.path.abspath(sys.executable)).lower() == target.lower():
            return
        from tkinter import messagebox
        save_settings(app_install_offered=True)
        if messagebox.askyesno("VPN Tool", "Install VPN Tool so it's in the Start menu?\n\n"
                                           "You can delete the downloaded copy afterwards.",
                               parent=self.root):
            ok, msg = install_app_copy()
            self.model.event(msg, GREEN if ok else RED)

    # ------------------------------------------------------------- engine thread
    def _engine(self):
        while True:
            op = self.jobs.get()
            self.op = op
            CANCEL.clear()
            try:
                if op == "status":
                    self._op_status()
                elif op == "connect":
                    nif = self._op_connect()
                    if nif and self.watch_on:
                        self.op = "watch"
                        self._op_watch(nif)
                elif op == "watch":
                    nif = current_nif()
                    if nif:
                        self._op_watch(nif)
                elif op == "disconnect":
                    self.watch_stop.set()
                    step_disconnect()
                elif op == "routes_off":
                    step_remove_routes()
                elif op == "update":
                    STATS.pop("updated_to", None)
                    mode_update()
                    if STATS.get("updated_to"):
                        self.ui.put(self._offer_restart)
            except KeyboardInterrupt:
                if Step.current and not Step.current.done:
                    Step.current.fail("Cancelled")
                self.model.event("Cancelled", YELLOW)
            except Exception as e:
                if Step.current and not Step.current.done:
                    Step.current.fail(f"{type(e).__name__}: {e}")
                self.model.event(f"Error: {type(e).__name__}: {e}", RED)
            finally:
                self.model.act = None
                self.op = None
                self.watch_stop.clear()
                a = tunnel_adapter()
                self.connected = bool(a)
                if op != "status":
                    self.model.set_row("VPN", GREEN if a else GREY,
                                       f"Connected · {a}" if a else "Not connected")

    def _op_status(self):
        m = self.model
        a = tunnel_adapter()
        m.set_row("VPN", GREEN if a else GREY, f"Connected · {a}" if a else "Not connected")
        nif = current_nif()
        if not nif:
            m.set_row("Routes", RED, "No internet interface (is Wi-Fi connected?)")
            return
        try:
            want, d, ad = plan(nif, forward_table())
            m.set_row("Routes", GREEN if not (d or ad) else GREY,
                      f"{len(want)} routes via {nif.short()}" if not (d or ad) else "Not added yet")
        except Exception:
            pass
        ms = tcp_ms(*CHECK_TARGETS[0])
        m.set_row("Internet", GREEN if ms is not None else RED,
                  f"Reachable via {nif.alias} · {ms:.0f} ms" if ms is not None else "No answer")
        m.set_row("Watch", GREY, "On - starts when connected" if self.watch_on else "Off")
        if a and self.watch_on:
            self.jobs.put("watch")

    def _op_connect(self):
        if not ensure_packages(["pywinauto", "pyotp", "keyring"]):
            return None
        pre = None
        if ROUTES_BEFORE_CONNECT and not tunnel_adapter():
            pre = step_routes(why="adding routes before connecting")
        if not step_vpn():
            return None
        self.connected, self.up_since = True, time.time()
        nif = step_routes(prefer=pre, why="checking routes after connect" if pre else None)
        if nif:
            step_check(nif)
            say(f"All set - internet via {nif.alias}.", WHITE, GREEN)
        return nif

    def _op_watch(self, nif):
        self.watch_stop.clear()
        watch_loop(nif, stop_event=self.watch_stop)
        self.model.set_row("Watch", GREY, "Off" if not self.watch_on else "Stopped")

    def _offer_restart(self):
        from tkinter import messagebox
        if messagebox.askyesno("VPN Tool", f"Updated to v{STATS.get('updated_to')}. Restart now?",
                               parent=self.root):
            restart_self(["app"])
            self.quit()

    def mainloop(self):
        self.root.mainloop()


# ---- helpers the app uses
STARTUP_TASK = "VPN Tool"


def _self_command(extra):
    """How to start this program again (exe or script)."""
    if FROZEN:
        return [sys.executable] + extra
    py = sys.executable.replace("python.exe", "pythonw.exe") if "app" in extra else sys.executable
    return [py, os.path.abspath(sys.argv[0])] + extra


def restart_self(extra):
    reset_frozen_env()
    with contextlib.suppress(Exception):
        subprocess.Popen(_self_command(extra), close_fds=True)


def startup_task_exists() -> bool:
    try:
        return subprocess.run(["schtasks", "/query", "/tn", STARTUP_TASK], capture_output=True,
                              creationflags=CREATE_NO_WINDOW).returncode == 0
    except Exception:
        return False


def set_startup_task(on: bool) -> bool:
    """A logon task with highest privileges: starts the app in the tray, no admin prompt."""
    try:
        if not on:
            return subprocess.run(["schtasks", "/delete", "/tn", STARTUP_TASK, "/f"], capture_output=True,
                                  creationflags=CREATE_NO_WINDOW).returncode == 0
        tr = subprocess.list2cmdline(_self_command(["app", "--autostart"]))
        r = subprocess.run(["schtasks", "/create", "/tn", STARTUP_TASK, "/tr", tr, "/sc", "onlogon",
                            "/rl", "highest", "/delay", "0000:20", "/f"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


def app_install_dir():
    return os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "VPN Tool")


def install_app_copy():
    """Copy VPNTool.exe to %LOCALAPPDATA%\\Programs\\VPN Tool and add a Start-menu shortcut."""
    try:
        d = app_install_dir()
        os.makedirs(d, exist_ok=True)
        dest = os.path.join(d, APP_ASSET)
        if os.path.abspath(sys.executable).lower() != dest.lower():
            shutil.copy2(sys.executable, dest)
        lnk = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu",
                           "Programs", "VPN Tool.lnk")
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%s');$s.TargetPath='%s';"
              "$s.Arguments='app';$s.WorkingDirectory='%s';$s.Save()") % (lnk, dest, d)
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)
        save_settings(style="app")
        return True, "Installed - find VPN Tool in the Start menu"
    except Exception as e:
        return False, f"Install failed: {e}"


OWN_EXES = {"vpn.exe", "vpntool.exe", "python.exe", "pythonw.exe", "py.exe"}


def console_owner():
    """None = no console; True = a console made just for us (safe to hide/close);
    False = someone's shell (cmd/PowerShell/Terminal) - leave it alone."""
    try:
        k32 = ctypes.windll.kernel32
        if not k32.GetConsoleWindow():
            return None
        pids = (wintypes.DWORD * 32)()
        n = k32.GetConsoleProcessList(pids, 32)
        names = {_proc_name(pids[i]).lower() for i in range(min(n, 32))}
        return not (names - OWN_EXES)
    except Exception:
        return None


def drop_console():
    """Hide and leave a console that exists only because vpn.exe is a console program."""
    with contextlib.suppress(Exception):
        k32, user32 = ctypes.windll.kernel32, ctypes.windll.user32
        hwnd = k32.GetConsoleWindow()
        if hwnd:
            user32.ShowWindow(hwnd, 0)           # SW_HIDE
        k32.FreeConsole()


def set_dpi_aware():
    """Draw sharply on high-DPI screens (must run before the first window)."""
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # per-monitor v2
        return
    except Exception:
        pass
    for fn in (lambda: ctypes.windll.shcore.SetProcessDpiAwareness(2),
               lambda: ctypes.windll.user32.SetProcessDPIAware()):
        with contextlib.suppress(Exception):
            fn()
            return


def install_crash_log():
    """Any crash in the app (main thread, engine thread, Tk callbacks) goes to vpn.log."""
    import traceback

    def dump(kind, et, ev, tb):
        log(f"CRASH ({kind}): " + "".join(traceback.format_exception(et, ev, tb)).replace("\n", " | "))
    sys.excepthook = lambda et, ev, tb: dump("main", et, ev, tb)
    threading.excepthook = lambda a: dump(f"thread {a.thread.name if a.thread else '?'}",
                                          a.exc_type, a.exc_value, a.exc_traceback)


def run_app(autostart=False):
    """Start the window + tray app (needs admin, like the terminal version)."""
    global APP_MODE, APP_UI, DASH
    owner = console_owner()
    if owner is False:
        launch_app_and_exit()                    # typed in a shell: run apart, give the prompt back
    elif owner:
        drop_console()                           # a console made just for us: hide and leave it
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    set_dpi_aware()                              # before ANY window exists, or Windows blurs it
    for name in ("stdout", "stderr"):
        st = getattr(sys, name)
        try:
            ok = st is not None and st.fileno() >= 0
        except Exception:
            ok = False
        if not ok:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    install_crash_log()
    APP_MODE = True
    if not is_admin():
        if relaunch_as_admin():
            sys.exit(0)
        with contextlib.suppress(Exception):
            ctypes.windll.user32.MessageBoxW(0, "VPN Tool needs administrator rights.", "VPN Tool", 0x10)
        sys.exit(1)
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\VPNToolApp")
    if ctypes.windll.kernel32.GetLastError() == 183:          # ERROR_ALREADY_EXISTS
        ctypes.windll.user32.MessageBoxW(0, "VPN Tool is already running - look for the bolt icon "
                                            "next to the clock.", "VPN Tool", 0x40)
        sys.exit(0)
    if not ensure_packages(["pystray", "PIL"]):
        ctypes.windll.user32.MessageBoxW(0, "Couldn't install pystray / pillow - see the log.",
                                         "VPN Tool", 0x10)
        sys.exit(1)
    log(f"===== app v{TOOL_VERSION} started ({'exe' if FROZEN else 'script'}) =====")
    try:
        app = VpnApp(autostart=autostart)
        APP_UI = app
        DASH = app.model
        app.root.report_callback_exception = lambda et, ev, tb: sys.excepthook(et, ev, tb)
        app.mainloop()
    except Exception:
        sys.excepthook(*sys.exc_info())
        with contextlib.suppress(Exception):
            ctypes.windll.user32.MessageBoxW(0, f"VPN Tool stopped because of an error.\n"
                                                f"Details are in {LOG_FILE}", "VPN Tool", 0x10)
    _ = mutex


DETACHED = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def launch_app_and_exit():
    """`vpn` with style=app: start the app as its own process WITHOUT a console (so closing
    this terminal can't kill it), then leave. Uses VPNTool.exe if installed, else this exe."""
    cands = [os.path.join(app_install_dir(), APP_ASSET),
             os.path.join(os.path.dirname(os.path.abspath(sys.executable)), APP_ASSET)]
    exe = next((c for c in cands if FROZEN and os.path.exists(c)), None)
    reset_frozen_env()
    try:
        if exe:
            cmd = [exe, "app"]
        elif FROZEN:
            cmd = [sys.executable, "app"]      # vpn.exe itself, started with no console
        else:
            cmd = _self_command(["app"])       # pythonw
        subprocess.Popen(cmd, close_fds=True, creationflags=DETACHED,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        log(f"couldn't start the app: {e}")
        return False
    os._exit(0)


# ================================================================ update ===
def _http_get(url, timeout=8) -> bytes:
    """GET with the Windows/system proxy settings (urllib reads them itself)."""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": f"vpn-tool/{TOOL_VERSION}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def remote_version():
    """(version, script bytes) of the latest vpn.py on GitHub."""
    raw = _http_get(f"https://raw.githubusercontent.com/{UPDATE_REPO}/{UPDATE_BRANCH}/vpn.py")
    m = re.search(rb'^TOOL_VERSION\s*=\s*"(\d+(?:\.\d+)?)"', raw, re.M)
    if not m:
        raise ValueError("no TOOL_VERSION in the downloaded file")
    return m.group(1).decode(), raw


def changes_since(version):
    """CHANGELOG.md entries newer than `version` (headings like '## 20261211')."""
    try:
        text = _http_get(f"https://raw.githubusercontent.com/{UPDATE_REPO}/{UPDATE_BRANCH}/CHANGELOG.md").decode("utf-8", "replace")
    except Exception:
        return []
    lines, take = [], False
    for line in text.splitlines():
        m = re.match(r"^##\s+\[?v?(\d{8}(?:\.\d+)?)", line)
        if m:
            take = ver_key(m.group(1)) > ver_key(version)
        elif take and line.strip().startswith(("-", "*")):
            lines.append(line.strip().lstrip("-* ").strip())
    return lines


def background_update_check():
    """Quietly check once a day; show a hint if a newer version exists."""
    if not UPDATE_CHECK_HOURS or not UPDATE_REPO:
        return
    st = load_settings()
    if time.time() - st.get("update_checked", 0) < UPDATE_CHECK_HOURS * 3600:
        newer = st.get("update_available")
        if newer and ver_key(newer) > ver_key(TOOL_VERSION):
            say(f"Update available: v{newer} - run  vpn update", WHITE, ACCENT)
        return

    def work():
        with contextlib.suppress(Exception):
            ver, _ = remote_version()
            save_settings(update_checked=time.time(), update_available=ver)
            if ver_key(ver) > ver_key(TOOL_VERSION):
                say(f"Update available: v{ver} - run  vpn update", WHITE, ACCENT)
    threading.Thread(target=work, daemon=True).start()


def mode_update():
    s = Step("Update", UPDATE_REPO, "Checking")
    if FROZEN:
        try:
            s.update("checking the latest version")
            ver, _ = remote_version()
        except Exception as e:
            s.fail(f"can't reach GitHub ({type(e).__name__}) - behind a proxy or offline?")
            out()
            return
        save_settings(update_checked=time.time(), update_available=ver)
        if ver_key(ver) <= ver_key(TOOL_VERSION):
            s.ok(f"you have the latest version (v{TOOL_VERSION})")
            out()
            return
        asset = APP_ASSET if APP_BUILD else CLI_ASSET
        url = f"https://github.com/{UPDATE_REPO}/releases/download/v{ver}/{asset}"
        try:
            s.update(f"downloading {asset} v{ver}")
            new = _http_get(url, timeout=180)
        except Exception as e:
            if "404" in str(e):
                s.warn(f"v{ver} is out, but its {asset} isn't ready yet (still building) - "
                       "try again in a few minutes")
            else:
                s.fail(f"download failed: {e}")
            out()
            return
        if len(new) < 1_000_000 or new[:2] != b"MZ":            # sanity: a real Windows exe
            s.fail(f"the download doesn't look like {asset} - nothing changed")
            out()
            return
        try:
            exe = sys.executable
            old = exe + ".old"
            with contextlib.suppress(OSError):
                os.remove(old)
            os.replace(exe, old)                    # a running exe can be renamed, not overwritten
            with open(exe, "wb") as f:
                f.write(new)
        except Exception as e:
            s.fail(f"update failed: {e}")
            out()
            return
        for line in changes_since(TOOL_VERSION)[:12]:
            s.note(line)
        s.ok(f"updated v{TOOL_VERSION} → v{ver} · previous version kept as {os.path.basename(sys.executable)}.old")
        STATS["updated_to"] = ver
        out()
        return
    try:
        s.update("reading the latest version")
        ver, raw = remote_version()
    except Exception as e:
        s.fail(f"can't reach GitHub ({type(e).__name__}) - behind a proxy or offline?")
        out()
        return
    save_settings(update_checked=time.time(), update_available=ver)
    if ver_key(ver) <= ver_key(TOOL_VERSION):
        s.ok(f"you have the latest version (v{TOOL_VERSION})")
        out()
        return
    script = os.path.abspath(sys.argv[0])
    try:
        compile(raw, "vpn.py", "exec")              # never install a broken download
        shutil.copy2(script, script + ".bak")
        with open(script, "wb") as f:
            f.write(raw)
    except Exception as e:
        s.fail(f"update failed: {e} - nothing changed")
        out()
        return
    for line in changes_since(TOOL_VERSION)[:12]:
        s.note(line)
    s.ok(f"updated v{TOOL_VERSION} → v{ver} · previous version saved as vpn.py.bak")
    out()


# ================================================================= modes ===
def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def ensure_packages(modules):
    """Install missing pip packages on first run (skipped in the .exe build)."""
    if FROZEN:
        return True
    missing = [m for m in modules if importlib.util.find_spec(m) is None]
    if not missing:
        return True
    names = [PACKAGES[m] for m in missing]
    s = Step("Setup", "first run", "Installing")
    s.note("missing: " + ", ".join(names))
    s.update("pip install " + " ".join(names))
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "-q", *PIP_EXTRA_ARGS, *names],
                       capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    importlib.invalidate_caches()
    still = [m for m in missing if importlib.util.find_spec(m) is None]
    if r.returncode != 0 or still:
        err = (r.stderr or r.stdout).strip().splitlines()
        s.note(err[-1] if err else "pip failed", RED)
        s.fail("couldn't install - behind a proxy? set PIP_EXTRA_ARGS at the top")
        return False
    s.ok("installed " + ", ".join(names))
    return True


def relaunch_as_admin():
    """Re-run elevated - inside Windows Terminal if it's installed, so glyphs render."""
    try:
        app = APP_MODE or (sys.argv[1:2] == ["app"])
        if FROZEN:
            cmd = [sys.executable] + sys.argv[1:]
        else:
            py = sys.executable
            py = py.replace("python.exe", "pythonw.exe") if app else py.replace("pythonw.exe", "python.exe")
            cmd = [py, os.path.abspath(sys.argv[0])] + sys.argv[1:]
        cwd = os.path.dirname(cmd[0] if FROZEN else cmd[1])
        shell = ctypes.windll.shell32.ShellExecuteW
        reset_frozen_env()                 # ShellExecute passes our environment on
        wt = None if app else shutil.which("wt.exe")
        if wt:
            params = subprocess.list2cmdline(["-w", "new", "-d", cwd] + cmd)
            if shell(None, "runas", wt, params, cwd, 1) > 32:
                return True
        return shell(None, "runas", cmd[0], subprocess.list2cmdline(cmd[1:]), cwd, 1) > 32
    except Exception:
        return False


def need_admin():
    if is_admin():
        return
    say("Asking Windows for administrator rights…", GREY, ACCENT)
    if relaunch_as_admin():
        sys.exit(0)
    say("Needs administrator rights - right-click → Run as administrator", RED)
    if msvcrt:
        out(f"\n{fg(GREY)}  press any key to exit{RESET}", end="")
        msvcrt.getwch()
    sys.exit(1)


def mode_connect(routes_only=False, watch=False):
    need_admin()
    t0 = time.perf_counter()
    start_dash(MODES["routes" if routes_only else "watch" if watch else "connect"])
    background_update_check()
    log(f"===== vpn {'routes' if routes_only else 'watch' if watch else 'connect'} started =====")
    if not routes_only and not ensure_packages(["pywinauto", "pyotp", "keyring"]):
        finish(False, t0, "Missing Python packages.")
    pre = None
    if not routes_only and ROUTES_BEFORE_CONNECT and not tunnel_adapter():
        pre = step_routes(why="adding routes before connecting, so internet keeps working when the tunnel comes up")
    if not routes_only and not step_vpn():
        finish(False, t0, "VPN not connected." + (" Routes are in place (harmless while the VPN is down)."
                                                  if pre else " Routes left unchanged."))
    nif = step_routes(prefer=pre, why="checking routes after connect" if pre else None)
    if not nif:
        finish(False, t0, "Routes failed.")
    if step_check(nif):
        msg = (f"All set - internet via {nif.alias}." if routes_only
               else f"All set - VPN connected, internet via {nif.alias}.")
        finish(True, t0, msg, watch_nif=None if routes_only else nif, watch=watch)
    finish(False, t0, "Routes added, but the internet check failed.")


def mode_off():
    need_admin()
    t0 = time.perf_counter()
    s = Step("Routes", "remove", "Cleaning")
    try:
        rows = tool_routes(forward_table())
        if not rows:
            s.ok("No tool routes present")
        else:
            s.update(f"removing {len(rows)}")
            fails = [rc for rc in (iphlpapi.DeleteIpForwardEntry(ctypes.byref(r)) for r in rows) if rc]
            if fails:
                s.note("Windows refused some deletes - using route.exe", YELLOW)
                for c in {str(n) for n in wanted_routes()} | set(LEGACY_ROUTES):
                    net = ipaddress.ip_network(c)
                    _route_exe(["delete", str(net.network_address), "mask", str(net.netmask)])
            s.ok(f"{len(rows)} routes removed")
    except Exception as e:
        s.fail(str(e))
        finish(False, t0, "Could not remove the routes.")
    finish(True, t0, "Done - internet goes through the VPN again.")


def mode_setup():
    if not ensure_packages(["pyotp", "keyring"]):
        return
    import keyring
    import pyotp
    out(f"{fg(ACCENT)}?{RESET} {BOLD}TOTP secret{RESET} {fg(GREY)}(base32 from the authenticator backup · input hidden){RESET}")
    secret = getpass.getpass(f"  {fg(ACCENT)}>{RESET} ").replace(" ", "").strip()
    out()
    try:
        code = pyotp.TOTP(secret).now()
    except Exception:
        say("That doesn't look like a valid base32 secret.", RED)
        return
    keyring.set_password(KEYRING_SERVICE, "totp", secret)
    left = 30 - int(time.time()) % 30
    say(f"Saved. Current code is {BOLD}{code[:3]} {code[3:]}{RESET}{fg(WHITE)} ({left}s left) - "
        f"it should match the extension.", WHITE, GREEN)
    out()


INSPECT_TITLE_STARTS = ("ivanti secure access", "pulse secure", "connect to:", "error info")
NOT_IVANTI = ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "claude.exe",
              "windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe",
              "code.exe", "explorer.exe", "outlook.exe", "teams.exe", "ms-teams.exe", "notepad.exe")


def looks_like_ivanti(title: str, exe: str) -> bool:
    """A real Ivanti window: owned by an Ivanti/Pulse program, or titled like one
    (and not a browser tab / terminal that merely mentions Ivanti)."""
    exe_l, title_l = exe.lower(), title.lower().strip()
    if "pulse" in exe_l or "ivanti" in exe_l:
        return True
    if exe_l in NOT_IVANTI:
        return False
    return title_l.startswith(INSPECT_TITLE_STARTS)


def _proc_name(pid):
    """Executable name of a process id (Windows only)."""
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return "?"
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(520)
        ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        k32.CloseHandle(h)
        return os.path.basename(buf.value) if ok else "?"
    except Exception:
        return "?"


def mode_inspect():
    """Dump every Ivanti-looking window, whichever program owns it (Classic = Pulse.exe,
    New-UX may be another process)."""
    if not ensure_packages(["pywinauto"]):
        return
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from pywinauto import Desktop
    subprocess.Popen([pulse_exe(), "-show"])
    say("Open each Ivanti window, press Enter to dump it, q + Enter to quit.", GREY, ACCENT)
    while input(f"\n{fg(ACCENT)}>{RESET} ").strip().lower() != "q":
        found = 0
        try:
            wins = Desktop(backend="uia").windows()
        except Exception as e:
            out(f"  {fg(RED)}could not list windows: {e}{RESET}")
            continue
        for w in wins:
            try:
                title = w.window_text() or ""
                pid = w.element_info.process_id
                exe = _proc_name(pid)
            except Exception:
                continue
            if not looks_like_ivanti(title, exe):
                continue
            found += 1
            info = w.element_info
            out(f"\n{fg(GREEN)}●{RESET} {BOLD}{title or '(no title)'}{RESET}  "
                f"{fg(GREY)}process={exe} pid={pid} class={info.class_name} "
                f"framework={getattr(info, 'framework_id', '?')}{RESET}")
            first = True
            try:
                kids = w.descendants()
            except Exception as e:
                out(f"     {fg(RED)}could not read controls: {e}{RESET}")
                continue
            if not kids:
                out(f"     {fg(YELLOW)}(no controls exposed){RESET}")
            for c in kids:
                i = c.element_info
                val = ""
                if i.control_type == "Edit":
                    with contextlib.suppress(Exception):
                        val = "  <filled>" if c.get_value() else "  <empty>"
                pre = f"  {fg(GREY)}{G['elbow']}{RESET}  " if first else "     "
                first = False
                out(f"{pre}{i.control_type:<10} {fg(GREY)}{i.name!r:<42} "
                    f"id={i.automation_id} class={i.class_name}{val}{RESET}")
        if not found:
            out(f"  {fg(YELLOW)}no Ivanti windows found - is one open on screen?{RESET}")


def mode_profile():
    s = Step("Profile", "choose", "Choosing")
    profile, names = pick_profile(s, force=True)
    if not names:
        s.fail("couldn't read Ivanti's connection list")
    else:
        s.ok(f"{profile} will be used by default")
    out()


OLD_TOOL_NAMES = ("vpn", "vpnoff")
OLD_TOOL_EXTS = (".bat", ".cmd", ".lnk", ".exe", ".py", ".url")


def find_old_install():
    """Old launchers/scripts in the home folder. Win+R looks there FIRST, so they would win."""
    home = os.path.expanduser("~")
    me = os.path.abspath(sys.argv[0]).lower()
    found = []
    for base in OLD_TOOL_NAMES:
        for ext in OLD_TOOL_EXTS:
            p = os.path.join(home, base + ext)
            if os.path.isfile(p) and os.path.abspath(p).lower() != me:
                found.append(p)
    return found


def mode_install():
    """Create vpn.cmd / vpnoff.cmd so Win+R → vpn runs this script."""
    s = Step("Install", "Win+R launchers", "Installing")
    target = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps")
    if not os.path.isdir(target):
        s.fail(f"folder not found: {target}")
        return

    # ---- older VPN tool in the home folder?
    old = find_old_install()
    kept_old = False
    if old:
        s.note("found an older VPN tool in your home folder (Win+R would still start it):", YELLOW)
        for p in old:
            s.note(f"  {os.path.basename(p)}", YELLOW)
        s.pause()
        try:
            pick = choose("What should I do with the old files?", [
                "Back them up and install   (moved to a vpn_backup folder - recommended)",
                "Install, leave them as they are",
                "Cancel",
            ])
        finally:
            s.resume()
        if pick == 2:
            s.skip("cancelled - nothing changed")
            out()
            return
        if pick == 0:
            backup = os.path.join(os.path.expanduser("~"), "vpn_backup_" + time.strftime("%Y%m%d_%H%M%S"))
            try:
                os.makedirs(backup, exist_ok=True)
                for p in old:
                    shutil.move(p, os.path.join(backup, os.path.basename(p)))
                s.note(f"backed up {len(old)} file(s) to {backup}")
            except OSError as e:
                s.fail(f"backup failed: {e} - nothing installed")
                out()
                return
        else:
            kept_old = True

    # ---- write the launchers
    try:
        if FROZEN:
            # the exe itself goes into the Win+R folder; vpnoff.cmd calls it with "off"
            dest = os.path.join(target, "vpn.exe")
            if os.path.abspath(sys.executable).lower() != dest.lower():
                shutil.copy2(sys.executable, dest)
            s.note(f"vpn.exe  →  {dest}")
            with open(os.path.join(target, "vpnoff.cmd"), "w", encoding="ascii", errors="replace") as f:
                f.write(f'@"{dest}" off\r\n')
            s.note("vpnoff.cmd  →  vpn.exe off")
            with contextlib.suppress(OSError):          # an old vpn.cmd would win over vpn.exe
                os.remove(os.path.join(target, "vpn.cmd"))
        else:
            py = sys.executable.replace("pythonw.exe", "python.exe")
            script = os.path.abspath(sys.argv[0])
            for name, args in {"vpn.cmd": "%*", "vpnoff.cmd": "off"}.items():
                with open(os.path.join(target, name), "w", encoding="ascii", errors="replace") as f:
                    f.write(f'@"{py}" "{script}" {args}\r\n')
                s.note(f"{name}  →  {script} {'' if args == '%*' else args}".rstrip())
    except OSError as e:
        s.fail(str(e))
        return
    save_settings(install_offered=True)

    if kept_old:
        s.warn("installed, but the old files in your home folder still win in Win+R")
        out()
        return
    # another 'vpn' somewhere in PATH before ours?
    found = shutil.which("vpn")
    if found and os.path.dirname(found).lower() != target.lower():
        s.warn(f"another 'vpn' wins first: {found} - rename or delete it")
        out()
        return
    s.ok("done - press Win+R and type  vpn  (or  vpnoff)")
    out()


def mode_help():
    rows = [("vpn", "connect Ivanti if needed, then add routes (terminal or app, your choice)"),
            ("vpn app", "open the window + tray app"),
            ("vpn terminal", "connect in the terminal, whatever your choice"),
            ("vpn style", "choose what `vpn` opens:  vpn style app | terminal"),
            ("vpn watch", "connect, then keep watching and auto-reconnect"),
            ("vpn routes", "only add routes"),
            ("vpn off", "remove the routes"),
            ("vpn setup", "save the TOTP secret"),
            ("vpn profile", "choose which Ivanti connection to use"),
            ("vpn install", "create the Win+R launchers (vpn, vpnoff)"),
            ("vpn update", "update to the latest version from GitHub"),
            ("vpn inspect", "dump Ivanti window controls"),
            ("vpn help", "show this list")]
    for cmd, what in rows:
        out(f"  {fg(ACCENT)}{cmd:<13}{RESET}{fg(GREY)}{what}{RESET}")
    out()


MODES = {"connect": "connect + split-tunnel", "watch": "connect + watch & auto-reconnect", "routes": "split-tunnel only",
         "off": "remove routes", "setup": "save TOTP secret", "inspect": "inspect Ivanti",
         "profile": "choose Ivanti connection", "install": "create Win+R launchers",
         "update": "update from GitHub", "style": "terminal or app",
         "help": "help"}


def offer_install():
    """vpn.exe started from somewhere else (e.g. Downloads): offer the Win+R setup once."""
    if not (FROZEN and msvcrt) or load_settings().get("install_offered"):
        return
    target = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps")
    if os.path.dirname(os.path.abspath(sys.executable)).lower() == target.lower():
        return
    q = f"{fg(ACCENT)}?{RESET} Set up {BOLD}Win+R → vpn{RESET} so you can start the tool from anywhere?"
    end = time.time() + 30
    ans = "y"
    while time.time() < end:
        out(f"\r{q} {fg(GREY)}(Y / n · yes in {int(end - time.time()) + 1}s){RESET}{CLR}", end="")
        if msvcrt.kbhit():
            ch = msvcrt.getwch().lower()
            if ch in ("y", "n", "\r"):
                ans = "n" if ch == "n" else "y"
                break
        time.sleep(0.1)
    out("\n")
    save_settings(install_offered=True)
    if ans == "y":
        mode_install()
        say("From now on: press Win+R, type  vpn  and press Enter. You can delete the downloaded copy.",
            WHITE, GREEN)
        out()


def reset_frozen_env():
    """Before vpn.exe starts another copy of itself: drop the variables that point to OUR
    unpack folder (_MEI...), which is deleted when we exit - the new copy must unpack fresh."""
    if not FROZEN:
        return
    for k in list(os.environ):
        if k.startswith("_PYI") or k in ("_MEIPASS2", "_MEIPASS"):
            os.environ.pop(k, None)
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"


def maybe_move_to_terminal(mode):
    """vpn.exe is started elevated, and Windows always puts elevated programs in the old
    console (small font, white title bar, scrollbar). If this console was opened just for us
    (Win+R / double-click - not a cmd window you were using), reopen in Windows Terminal.
    We're already admin, so Windows Terminal starts as admin too: no second prompt."""
    if os.name != "nt" or not PREFER_WINDOWS_TERMINAL or os.environ.get("WT_SESSION"):
        return
    if mode not in ("connect", "watch", "routes", "off"):
        return                                     # short commands: stay where you typed them
    wt = shutil.which("wt.exe") or shutil.which("wt")
    if not wt:
        return
    try:
        pids = (wintypes.DWORD * 32)()
        n = ctypes.windll.kernel32.GetConsoleProcessList(pids, 32)
        names = {_proc_name(pids[i]).lower() for i in range(min(n, 32))}
    except Exception:
        return
    shells = {"cmd.exe", "powershell.exe", "pwsh.exe", "bash.exe", "wsl.exe", "nu.exe",
              "windowsterminal.exe", "openconsole.exe", "code.exe"}
    if names & shells:
        return                                     # you ran it from a shell: stay in it
    if FROZEN:
        cmd = [sys.executable] + sys.argv[1:]
    else:
        cmd = [sys.executable.replace("pythonw.exe", "python.exe"),
               os.path.abspath(sys.argv[0])] + sys.argv[1:]
    try:
        reset_frozen_env()
        subprocess.Popen([wt, "-w", "new", "--title", "VPN Tool"] + cmd, close_fds=True)
    except Exception:
        return                                     # couldn't start it: just carry on here
    os._exit(0)


def ask_style():
    """First interactive run: terminal or app? Remembered; `vpn style …` changes it."""
    if not msvcrt or "style" in load_settings():
        return "terminal"
    q = f"{fg(ACCENT)}?{RESET} How should VPN Tool look?  {BOLD}[T]{RESET}erminal (this)  ·  {BOLD}[A]{RESET}pp (window + tray icon)"
    end = time.time() + 20
    pick = "terminal"
    while time.time() < end:
        out(f"\r{q} {fg(GREY)}(terminal in {int(end - time.time()) + 1}s){RESET}{CLR}", end="")
        if msvcrt.kbhit():
            ch = msvcrt.getwch().lower()
            if ch in ("t", "\r"):
                break
            if ch == "a":
                pick = "app"
                break
        time.sleep(0.1)
    out("\n")
    save_settings(style=pick)
    say(f"Saved: {pick}. Change it any time with  vpn style app  or  vpn style terminal.", GREY, ACCENT)
    return pick


def mode_style(args):
    pick = (args[1] if len(args) > 1 else "").lower()
    if pick not in ("app", "terminal"):
        cur = load_settings().get("style", "terminal")
        say(f"Current look: {cur}.  Use  vpn style app  or  vpn style terminal.", WHITE, ACCENT)
        out()
        return
    save_settings(style=pick)
    say(f"Saved: `vpn` now opens the {'app (window + tray icon)' if pick == 'app' else 'terminal view'}.",
        WHITE, GREEN)
    out()


def main():
    args = [a.strip().lower().lstrip("/") for a in sys.argv[1:]]
    stem = os.path.splitext(os.path.basename(sys.argv[0]))[0].lower()

    # the windowed build (VPNTool.exe) and `vpn app` open the app
    if (APP_BUILD and (not args or args[0] in ("app", "connect"))) or (args[:1] == ["app"]):
        run_app(autostart="--autostart" in args)
        return

    if any(a in DELETE_FLAGS or "/" + a in DELETE_FLAGS for a in args) or \
            any(h in stem for h in DELETE_NAME_HINTS):
        mode = "off"
    else:
        mode = args[0] if args else "connect"
        if mode == "terminal":                  # connect in the terminal, whatever the style
            mode = "connect"
        elif mode not in MODES:
            mode = "help"
        elif not args and load_settings().get("style") == "app":
            launch_app_and_exit()               # exits; if it couldn't, carry on in the terminal

    maybe_move_to_terminal(mode)
    clear_screen()
    welcome(MODES[mode])
    if mode == "connect":
        offer_install()
        if not args and ask_style() == "app":
            launch_app_and_exit()
    if VT and mode in ("connect", "watch", "routes", "off"):
        out(CURSOR_HIDE, end="")   # hide cursor while animating

    try:
        {"connect": mode_connect, "watch": lambda: mode_connect(watch=True), "routes": lambda: mode_connect(routes_only=True),
         "off": mode_off, "setup": mode_setup, "profile": mode_profile, "install": mode_install, "update": mode_update, "inspect": mode_inspect,
         "style": lambda: mode_style(args), "help": mode_help}[mode]()
    except KeyboardInterrupt:
        if Step.current and not Step.current.done:
            Step.current.fail("Cancelled")
        if DASH:
            DASH.event("Cancelled.", YELLOW)
            time.sleep(1.2)
            stop_dash()
        say("Cancelled.", YELLOW)
        out(CURSOR_SHOW if VT else "")
        if mode in ("connect", "watch", "routes", "off"):
            time.sleep(1.5)
    finally:
        out(CURSOR_SHOW if VT else "", end="")


if __name__ == "__main__":
    main()