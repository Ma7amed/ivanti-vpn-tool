"""
VPN TOOL v2 - one command to get on the VPN *and* keep the internet working.

  1. Connects Ivanti Secure Access (Connect -> Proceed -> TOTP token) if it isn't up yet
  2. Adds split-tunnel routes so public internet goes out over Wi-Fi
  3. Checks that the internet really goes the right way

Usage:
  vpn                 connect (if needed) + routes, then offer to keep watching   [admin]
  vpn watch           connect + routes, then watch and auto-reconnect             [admin]
  vpn routes          routes only, don't touch Ivanti                             [admin]
  vpn off             remove the routes again                                     [admin]
  vpn setup           save the TOTP secret (Windows Credential Manager)
  vpn profile         choose which Ivanti connection to use (several profiles)
  vpn config          change settings (kept when you update)
  vpn install         create the Win+R launchers: vpn, vpnoff  (run once per user)
  vpn update          update to the latest version from GitHub
  vpn inspect         dump the Ivanti window controls (debugging)
  vpn help            show this list

First time on a new laptop:  python vpn.py install   then press Win+R and type  vpn

Requires:  pywinauto pyotp keyring (installed automatically on first run)
"""
import atexit
import contextlib
import ctypes
import getpass
import importlib.util
import json
import ipaddress
import glob
import os
import random
import shutil
import re
import socket
import subprocess
import sys
import textwrap
import threading
from collections import deque
import time
import uuid
import warnings
from ctypes import wintypes

try:
    import msvcrt
except ImportError:          # not Windows
    msvcrt = None

TOOL_VERSION = "20270102"
LAUNCHER_VERSION = 3         # raise it when launcher/vpnlauncher.c changes: installed copies then fetch it
TOOL_AUTHOR = "github.com/Ma7amed/ivanti-vpn-tool"
TOOL_DESCRIPTION = "Connect Ivanti VPN and keep internet access while it runs"

def ver_key(v: str):
    """'20261212' -> (20261212, 0), '20261212.2' -> (20261212, 2): sortable versions."""
    m = re.match(r"\s*v?(\d+)(?:\.(\d+))?", str(v or ""))
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


# --- updates from GitHub
UPDATE_REPO = "Ma7amed/ivanti-vpn-tool"     # owner/repo on GitHub
UPDATE_BRANCH = "main"
UPDATE_CHECK_HOURS = 4      # look for a newer version at every start, and this often while watching (0 = never)

# =============================================================== settings ===
# Don't edit these here: "vpn update" replaces this file. Use  vpn config  instead (see OPTIONS).
FINAL_DELAY_SECONDS = 4     # result stays on screen this long (any key keeps it open)
COUNTDOWN_SECONDS = 3
PREFER_WINDOWS_TERMINAL = True  # reopen in Windows Terminal when Windows gave us the old console
WATCH_PROMPT_SECONDS = 10   # "keep watching?" question at the end; no answer = close
WATCH_INTERVAL = 10         # seconds between checks while watching
# Account-lockout protection while watching:
WATCH_BACKOFF = [60, 120, 300, 600, 900]  # wait before retry #1, #2, ... (seconds)
WATCH_DEAD_RETRY = 900      # Ivanti's window doesn't react (lid closed?): try again after this many seconds
WATCH_MAX_FAILS = 5         # after this many failed reconnects in a row: stop if a login was among them,
                            # else (server down, nothing was sent) keep trying, this many seconds apart:
WATCH_SLOW_RETRY = 900
CLOCK_MAX_OFF = 45          # PC clock wrong by more seconds than this: codes would be rejected, send none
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
SESSION_WARN_MINUTES = 10     # watch mode: say so this long before the server ends the session
NX_ERROR_RETRIES = 3          # New-UX error page (e.g. "User input timeout (1382)"): press Retry this often
STALL_SECONDS = 90          # Ivanti "Connecting" with no progress this long -> restart it
PULSE_SERVICE = "PulseSecureService"   # background service the Ivanti UI talks to
PROFILE_COUNTDOWN = 5       # seconds to re-choose the saved Ivanti connection
CONNSTORE_CANDIDATES = [     # where Ivanti keeps its connection list
    r"C:\ProgramData\Pulse Secure\ConnectionStore\connstore.dat",
    r"C:\ProgramData\Ivanti Secure Access\ConnectionStore\connstore.dat",
]
SETTINGS_FILE = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "VPNTool", "vpn_settings.json")
CONFIG_FILE = os.path.join(os.path.dirname(SETTINGS_FILE), "config.txt")     # yours: vpn config
FROZEN = getattr(sys, "frozen", False)          # True when running as the built vpn.exe
PACKAGES = {"pywinauto": "pywinauto", "pyotp": "pyotp", "keyring": "keyring"}   # module -> pip name
TEST_VERSIONS = False       # also offer releases that are still being tested (pre-releases on GitHub)
PROXY = ""                  # e.g. "http://proxy.company.com:8080" - for pip and GitHub, not for the VPN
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
STATUS_WIDTH = "fit"              # status screen: "fit" = longest line, "full" = whole window
ACCENT_NAME = "random"            # or fix one: "claude", "lavender", "sky", "rose" (t in watch mode changes it)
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
# breathing dots, one cell wide in every font (the star glyphs are wider and sit off-centre)
PULSE = "●●●•" if FANCY else "●"          # resting: watching
BEAT = "●•" if FANCY else SPIN            # working: a step is running


def beat(tick) -> str:
    return BEAT[tick // (3 if FANCY else 1) % len(BEAT)]
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\]8;;[^\x07\x1b]*\x07")   # colours + links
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


VT = _enable_vt()
with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8")


def fg(rgb):
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m" if VT else ""


def sgr(code):
    return f"\x1b[{code}m" if VT else ""


RESET, BOLD, DIM, CLR = sgr(0), sgr(1), sgr(2), ("\x1b[K" if VT else "")
CURSOR_HIDE, CURSOR_SHOW = ("\x1b[?25l", "\x1b[?25h") if VT else ("", "")


def link(text: str, url: str) -> str:
    """A clickable link (Ctrl+click) in Windows Terminal; plain text elsewhere."""
    if VT and os.environ.get("WT_SESSION"):
        return f"\x1b]8;;{url}\x07{text}\x1b]8;;\x07"
    return text


def tool_link() -> str:
    return link(TOOL_AUTHOR, "https://" + TOOL_AUTHOR)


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


_TASKBAR = [None]


def taskbar(state: str):
    """Coloured bar on the Windows Terminal taskbar button:
    ok = green, busy = moving, wait = yellow, error = red, off = none."""
    if not (VT and os.environ.get("WT_SESSION")) or _TASKBAR[0] == state:
        return
    _TASKBAR[0] = state
    code = {"ok": "1;100", "busy": "3;0", "wait": "4;100", "error": "2;100", "off": "0;0"}[state]
    out(f"\x1b]9;4;{code}\x07", end="")


atexit.register(lambda: taskbar("off"))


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


WORDMARK = ("█ █ █▀█ █▄ █   ▀█▀ █▀█ █▀█ █  ",
            "▀▄▀ █▀▀ █ ▀█    █  █▄█ █▄█ █▄▄")


def logo_header(mode_text: str, width=None, w=None):
    """The VPN TOOL logo with version, mode and link beside it, and the accent rule."""
    w = w or cols()
    side = [f"{BOLD}v{TOOL_VERSION}{RESET}", f"{fg(GREY)}{mode_text}{RESET}", f"{fg(GREY)}{tool_link()}{RESET}"]
    width = width or min(w - 2, len(WORDMARK[0]) + 3 + vlen(tool_link()) + 2)
    lines = [""]
    if w >= len(WORDMARK[0]) + 40:
        lines += [f"  {fg(ACCENT)}{WORDMARK[0]}{RESET}   {side[0]}",
                  f"  {fg(ACCENT)}{WORDMARK[1]}{RESET}   {side[1]}",
                  f"  {' ' * len(WORDMARK[0])}   {side[2]}"]
    else:
        lines += [f"  {fg(ACCENT)}{G['star']} {BOLD}VPN Tool{RESET}  {side[0]}", f"  {side[1]} · {side[2]}"]
    lines.append(f"  {fg(ACCENT)}{'─' * (width - 2)}{RESET}")
    return lines


def welcome(mode_text: str):
    if not VT:
        out(f"VPN Tool v{TOOL_VERSION} - {mode_text} - {TOOL_AUTHOR}\n")
        return
    for line in logo_header(mode_text):
        out(line)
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
    Live status screen (redrawn in place, nothing scrolls):
      VPN TOOL wordmark + version / mode / link · accent rule ·
      status tree (Routes, Internet, VPN, Watch - all there from the start; the one being
      worked on shows live with its time) · recent tree (grey, red = failure) · footer
    """
    ROW_ORDER = ["Routes", "Internet", "VPN", "Watch"]
    PENDING = {"Routes": "waiting", "Internet": "checked after connecting",
               "VPN": "waiting", "Watch": "starts when connected"}
    WORDMARK = ("█ █ █▀█ █▄ █   ▀█▀ █▀█ █▀█ █  ",
                "▀▄▀ █▀▀ █ ▀█    █  █▄█ █▄█ █▄▄")

    def __init__(self, mode_text):
        self.mode_text = mode_text
        self.rows = {}                     # label -> (color, text, seconds or None)
        self.events = deque(maxlen=300)    # (time, text, color)
        self.act = None                    # {"verb", "detail", "t0", "row"} while a step runs
        self.idle = ""                     # set while watching
        self.bottom = None                 # footer override (questions, countdowns)
        self.c_retries = False             # what the key c does right now
        self.panel = None                  # (title, lines) shown instead of "recent"
        self.flash = None                  # (text, until) - a short confirmation in the footer
        self.paused = False
        self.tick = 0
        self._title = ""
        self._stop = threading.Event()
        with LOCK:
            sys.stdout.write("\x1b[2J\x1b[3J\x1b[H" + CURSOR_HIDE)
            sys.stdout.flush()
        threading.Thread(target=self._loop, daemon=True).start()

    # ---- model
    def set_row(self, label, color, text, secs=None):
        old = self.rows.get(label)
        if secs is None and old and old[1] == text:
            secs = old[2]
        self.rows[label] = (color, text, secs)

    def event(self, text, color=GREY):
        self.events.append((time.strftime("%H:%M:%S"), text, color))
        log(text)

    def unsay(self, *starts, last=8):
        """Take back recent lines that turned out to be misleading (they stay in the log)."""
        keep = [e for k, e in enumerate(list(self.events))
                if k < len(self.events) - last or not e[1].startswith(starts)]
        self.events.clear()
        self.events.extend(keep)

    # ---- drawing
    def _bottom_line(self):
        if self.bottom:
            return self.bottom
        if self.act:
            return f"  {fg(GREY)}esc to cancel{RESET}"
        if self.idle:
            if self.flash and time.time() < self.flash[1]:
                return f"  {self.flash[0]}"
            new = f"{fg(ACCENT)}u to update{RESET}{fg(GREY)} · " if UPDATE.ver else ""
            c = f"{RESET}{fg(ACCENT)}c to try again now{RESET}{fg(GREY)}" if self.c_retries else "c for a new session"
            return f"  {new}{fg(GREY)}esc to stop · {c} · r to redraw · t to change colour{RESET}"
        return ""

    def _row_line(self, branch, label, width, measure=False):
        """One status row: '├ ● Routes    text ................ 0.4s'"""
        spin = beat(self.tick)
        live_row = (self.act.get("row") or "Start") if self.act else None
        if live_row == label:
            el = time.perf_counter() - self.act["t0"]
            d = self.act.get("detail") or f"{self.act['verb'].lower()}…"
            mark, name, text, tcol, secs = fg(YELLOW) + spin, f"{BOLD}{label:<9}{RESET}", d, YELLOW, f"{el:.0f}s"
        elif label in self.rows:
            c, text, sec = self.rows[label]
            live = label == "Watch" and self.idle and not self.act
            mark = fg(c) + (PULSE[self.tick // 3 % len(PULSE)] if live else "●")
            name, tcol = f"{label:<9}", (None if c == GREEN else c)   # None = terminal's text colour
            secs = "" if sec is None or sec < 1 else (f"{sec:.1f}s" if sec < 10 else f"{sec:.0f}s")
        else:
            mark, name, text, tcol, secs = fg(GREY) + "○", f"{label:<9}", self.PENDING.get(label, ""), GREY, ""
        head = f"  {fg(GREY)}{branch}{RESET} {mark}{RESET} {name} "
        if measure:                                        # natural width, nothing cut
            return vlen(head) + len(text) + (len(secs) + 3 if secs else 0)
        avail = width - vlen(head) - (len(secs) + 2 if secs else 0)
        if len(text) > avail > 8:
            text = text[: avail - 1] + "…"                  # keep the time visible
        left = head + f"{fg(tcol) if tcol else ''}{text}{RESET}"
        room = width - vlen(left) - 1
        if secs and room > len(secs):
            return left + " " * (room - len(secs) + 1) + f"{fg(YELLOW if live_row == label else GREY)}{secs}{RESET}"
        return left

    def render(self):
        if self.paused:
            return
        try:
            size = os.get_terminal_size()
            w, h = max(50, size.columns), max(14, size.lines)
        except OSError:
            w, h = 100, 30
        wm = self.WORDMARK
        labels_ = list(self.ROW_ORDER) + [k for k in self.rows if k not in self.ROW_ORDER]
        if STATUS_WIDTH == "full":
            width = w - 2
        else:                                              # "fit": the longest line, logo at least
            need = max([len(wm[0]) + 3 + vlen(tool_link()) + 2] +
                       [self._row_line("├", l, 0, measure=True) for l in labels_])
            width = min(w - 2, need)
        side = [f"{BOLD}v{TOOL_VERSION}{RESET}", f"{fg(GREY)}{self.mode_text}{RESET}",
                f"{fg(GREY)}{tool_link()}{RESET}"]
        lines = logo_header(self.mode_text, width=width, w=w)

        # ---- status tree: every row from the start
        labels = list(self.ROW_ORDER)
        live_row = (self.act.get("row") or "Start") if self.act else None
        extra = [k for k in self.rows if k not in labels]
        if live_row and live_row not in labels and live_row not in extra:
            extra.append(live_row)                            # e.g. Setup while it runs
        labels += extra
        lines += ["", f"  {fg(GREY)}status{RESET}"]
        for k, label in enumerate(labels):
            lines.append(self._row_line("└" if k == len(labels) - 1 else "├", label, width))

        # ---- recent tree: grey, red dot = failure, the newest in white
        panel = self.panel
        lines += ["", f"  {fg(GREY)}{panel[0] if panel else 'recent'}{RESET}"]
        room = h - len(lines) - 2
        if panel:
            for k, x in enumerate(panel[1]):
                lines.append(f"  {fg(GREY)}{'└' if k == len(panel[1]) - 1 else '├'}{RESET} "
                             + textwrap.shorten(x, w - 6, placeholder=" …"))
            room = 0
        twidth = max(20, w - 1 - 16)
        shown = list(self.events)[-max(room, 0):] if room > 0 else []
        ev = []
        for n, (t, txt, c) in enumerate(shown):
            last = n == len(shown) - 1
            plain = ANSI_RE.sub("", txt)
            parts = textwrap.wrap(plain, twidth) if len(plain) > twidth else [plain]
            dot = fg(RED) if c == RED else fg(GREY)
            tc = "" if last else fg(GREY)                    # newest: terminal's own text colour
            for k, part in enumerate(parts or [""]):
                br = "└" if last and k == len(parts) - 1 else "│"
                ev.append(f"  {fg(GREY)}{br} {t}{RESET}  {dot}●{RESET} {tc}{part}{RESET}" if k == 0
                          else f"  {fg(GREY)}{br}{RESET} {' ' * 8}    {tc}{part}{RESET}")
        ev = ev[-room:] if room > 0 else []
        lines += ev if ev or panel else ([f"  {fg(GREY)}└ nothing yet{RESET}"] if room > 0 else [])
        lines = lines[: h - 1]
        while len(lines) < h - 1:
            lines.append("")
        lines.append(self._bottom_line())
        body = "\n".join(cut_ansi(l, w - 1) + CLR for l in lines)
        with LOCK:
            if self.paused:                     # a question took the screen meanwhile
                return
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
    tc = fg(color) if color not in (WHITE, None) else ""
    out(f"  {fg(GREY)}│{RESET} {fg(bullet_color or color)}●{RESET} {tc}{text}{RESET}")


class StepFailed(Exception):
    pass


class Suspended(StepFailed):
    """You suspended the VPN in Ivanti yourself - don't fight it."""


class ScreenLocked(StepFailed):
    """Ivanti can't be operated while Windows is locked."""


class Refused(StepFailed):
    """Ivanti said no to the password, the code or the account: counts for the lockout protection."""


class WindowDead(StepFailed):
    """Nothing could be pressed in Ivanti's window: no login was started. Typical with the lid closed."""


# Windows has several signals for "nobody can see the screen", and not every laptop sends them all
# (1 Jan: a closed lid without 'console display off'). {signal: 0 = off / closed}
_DISPLAY = {"signals": {}, "started": False}
POWER_SIGNALS = {
    "console display": "6fe69556-704a-47a0-8f24-c28d936fda47",
    "session display": "2b84c20e-ad23-4ddf-93db-05ffbd7efca5",
    "monitor power": "02731015-4510-4526-99e6-e5a17ebd1aee",
    "lid": "ba3e0f4d-b817-4094-a2d1-d56379e6a0f3",
}


def external_monitor() -> bool:
    """Is a screen other than the laptop's own in use? (True if Windows can't tell.)"""
    try:
        u32, n_paths, n_modes = ctypes.windll.user32, ctypes.c_uint32(), ctypes.c_uint32()
        if u32.GetDisplayConfigBufferSizes(2, ctypes.byref(n_paths), ctypes.byref(n_modes)):       # active ones
            return True
        paths = ctypes.create_string_buffer(72 * max(1, n_paths.value))       # DISPLAYCONFIG_PATH_INFO
        modes = ctypes.create_string_buffer(64 * max(1, n_modes.value))       # DISPLAYCONFIG_MODE_INFO
        if u32.QueryDisplayConfig(2, ctypes.byref(n_paths), paths, ctypes.byref(n_modes), modes, None):
            return True
        own = {0x80000000, 6, 11, 13}                     # internal, LVDS, embedded DisplayPort / UDI
        return any(int.from_bytes(paths.raw[72 * k + 36:72 * k + 40], "little") not in own
                   for k in range(n_paths.value))         # targetInfo.outputTechnology
    except Exception:
        return True


def screen_dark() -> bool:
    """Display off, or the lid closed with no other screen."""
    off = {name for name, value in _DISPLAY["signals"].items() if value == 0}
    if not off or idle_seconds() < 5:                     # you're using it: whatever a signal says
        return False
    return off != {"lid"} or not external_monitor()


def start_display_watch():
    """Ask Windows to tell us when the display turns off / on (lid closed, screen timeout).
    With the display off Windows pauses Ivanti's New-UX window, so nothing can be pressed."""
    if os.name != "nt" or _DISPLAY["started"]:
        return
    _DISPLAY["started"] = True

    def run():
        try:
            u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.DefWindowProcW.restype = LRESULT
            u32.CreateWindowExW.restype = wintypes.HWND
            u32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
            u32.RegisterPowerSettingNotification.restype = wintypes.HANDLE
            u32.RegisterPowerSettingNotification.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]

            class GUIDs(ctypes.Structure):
                _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16),
                            ("d", ctypes.c_ubyte * 8)]

            class PBS(ctypes.Structure):                 # POWERBROADCAST_SETTING
                _fields_ = [("PowerSetting", GUIDs), ("DataLength", wintypes.DWORD), ("Data", ctypes.c_ubyte * 4)]

            guids = {name: GUIDs.from_buffer_copy(uuid.UUID(g).bytes_le) for name, g in POWER_SIGNALS.items()}

            def proc(h, msg, wp, lp):
                if msg == 0x218 and wp == 0x8013:          # WM_POWERBROADCAST / PBT_POWERSETTINGCHANGE
                    p = ctypes.cast(lp, ctypes.POINTER(PBS)).contents
                    for name, g in guids.items():
                        if bytes(p.PowerSetting) == bytes(g):      # 0 off / closed, 1 on / open, 2 dimmed
                            if _DISPLAY["signals"].get(name) != p.Data[0]:
                                log(f"{name}: {('off', 'on', 'dimmed')[min(p.Data[0], 2)]}")
                            _DISPLAY["signals"][name] = p.Data[0]
                    return 1
                return u32.DefWindowProcW(h, msg, wp, lp)

            cb = WNDPROC(proc)
            _DISPLAY["cb"] = cb                              # keep it alive

            class WNDCLASS(ctypes.Structure):
                _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                            ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE),
                            ("hbrBackground", wintypes.HANDLE), ("lpszMenuName", wintypes.LPCWSTR),
                            ("lpszClassName", wintypes.LPCWSTR)]
            k32.GetModuleHandleW.restype = wintypes.HINSTANCE
            hinst = k32.GetModuleHandleW(None)
            wc = WNDCLASS(0, cb, 0, 0, hinst, None, None, None, None, "VPNToolDisplayWatch")
            u32.RegisterClassW(ctypes.byref(wc))
            hwnd = u32.CreateWindowExW(0, "VPNToolDisplayWatch", "", 0, 0, 0, 0, 0,
                                       wintypes.HWND(-3), None, hinst, None)   # HWND_MESSAGE
            missing = [name for name, g in guids.items()
                       if not hwnd or not u32.RegisterPowerSettingNotification(hwnd, ctypes.byref(g), 0)]
            if missing:
                log(f"display watch: not available: {', '.join(missing)}")
            if len(missing) == len(guids):
                return
            m = wintypes.MSG()
            while u32.GetMessageW(ctypes.byref(m), None, 0, 0) > 0:
                u32.TranslateMessage(ctypes.byref(m))
                u32.DispatchMessageW(ctypes.byref(m))
        except Exception as e:
            log(f"display watch: {e}")
    threading.Thread(target=run, daemon=True, name="display-watch").start()


def screen_unavailable() -> str:
    """Why Ivanti's window can't be operated right now: 'locked', 'off' (display off /
    lid closed) or '' when it's fine."""
    if screen_locked():
        return "locked"
    if screen_dark():
        return "off"
    return ""


def screen_locked() -> bool:
    """True while Windows is locked (the input desktop isn't the normal 'Default' one).
    Ivanti's window can't be read or pressed then, so reconnecting has to wait."""
    if os.name != "nt":
        return False
    try:
        u32 = ctypes.windll.user32
        u32.OpenInputDesktop.restype = wintypes.HANDLE
        h = u32.OpenInputDesktop(0, False, 0x0001)          # DESKTOP_READOBJECTS
        if not h:
            return True                                     # Winlogon desktop: locked
        try:
            buf = ctypes.create_unicode_buffer(64)
            need = wintypes.DWORD()
            u32.GetUserObjectInformationW(wintypes.HANDLE(h), 2, buf, ctypes.sizeof(buf), ctypes.byref(need))
            return buf.value.lower() != "default"
        finally:
            u32.CloseDesktop(wintypes.HANDLE(h))
    except Exception:
        return False


WATCHING = False                    # True inside watch mode: never stop to ask questions
RESUME = {}                         # after an update from watch mode: what the old version was doing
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
            DASH.act = {"verb": verb, "detail": "", "t0": self.t0, "row": STEP_ROW.get(name, name)}
            return
        if VT:
            out(self._header(fg(WHITE)))
            self._status()
            threading.Thread(target=self._spin, daemon=True).start()
        else:
            out(ANSI_RE.sub("", self._header("")))

    # ---- drawing
    def _header(self, bullet_color, extra=""):
        arg = f"  {fg(GREY)}{self.arg}{RESET}" if self.arg else ""
        return cut_ansi(f"  {fg(GREY)}├{RESET} {bullet_color}●{RESET} {BOLD}{self.name}{RESET}{arg}{extra}",
                        cols() - 1)

    def _status_line(self):
        g = beat(self.tick)
        el = int(time.perf_counter() - self.t0)
        info = f"{self.detail} · {el}s" if self.detail else f"{el}s"
        return cut_ansi(f"  {fg(GREY)}│{RESET}   {fg(ACCENT)}{g} {self.verb}…{RESET} "
                        f"{fg(GREY)}({info} · esc to cancel){RESET}", cols() - 1)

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
        prefix = f"  {fg(GREY)}│{RESET}     "
        self.notes += 1
        c = "" if color == "default" else (fg(color) if color else fg(GREY))
        return cut_ansi(prefix + c + text + RESET, cols() - 1)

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
            DASH.set_row(STEP_ROW.get(self.name, self.name), bullet, text, secs=el)
            if bullet in (RED, YELLOW):
                DASH.event(f"{STEP_ROW.get(self.name, self.name)}: {text}", bullet)
            return
        el = time.perf_counter() - self.t0
        took = f"{fg(GREY)}  {el:.1f}s" if el >= 1 else ""
        result = self._line(f"{text}{took}", color or "default")
        if VT:
            with LOCK:
                k = self.below + 1
                sys.stdout.write(f"\r{CLR}\x1b[{k}A\r{self._header(fg(bullet))}{CLR}\x1b[{k}B\r")
                sys.stdout.write(result + "\n")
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
    return "".join(res) + "…" + RESET + ("\x1b]8;;\x07" if "\x1b]8;;" in s else "")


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
    if msvcrt and msvcrt.kbhit():
        return msvcrt.getwch() in ("\x1b", "\x03")
    return False


def choose(question: str, options, default=0):
    """Claude-style picker: ❯ arrow keys / number, Enter to confirm. Erases itself."""
    idx = default

    def rows():
        lines = [f"  {fg(GREY)}{question}{RESET}"]
        for i, o in enumerate(options):
            br = "└" if i == len(options) - 1 else "├"
            if i == idx:
                lines.append(f"  {fg(GREY)}{br}{RESET} {fg(ACCENT)}{G['arrow']} {i + 1}. {BOLD}{o}{RESET}")
            else:
                lines.append(f"  {fg(GREY)}{br}   {i + 1}.{RESET} {o}")
        lines += ["", f"  {fg(GREY)}↑/↓ or number · enter to select · esc to cancel{RESET}"]
        return lines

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
    if default:                                   # you said yes before: just watch, no question
        if DASH:
            DASH.event("keep watching: yes (your saved choice · Esc stops it)", GREEN)
        else:
            say("Keep watching: yes (your saved choice · Esc stops it)", GREY, GREEN)
        return True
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


class OneCopy:
    """Only one window may log in and watch. Two of them would press Ivanti's buttons at the same
    time and send more codes than the lockout protection allows.
    A named mutex says who it is (Windows frees it even after a crash); a named event asks the
    owner to hand over."""
    NAME = "Local\\VPNTool"

    def __init__(self):
        self.k32 = self.mutex = self.event = None
        self.mine = False

    def _open(self):
        if self.k32 or os.name != "nt":
            return
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k.CreateMutexW.restype = k.CreateEventW.restype = wintypes.HANDLE
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        for fn in (k.ReleaseMutex, k.SetEvent, k.ResetEvent):
            fn.argtypes = [wintypes.HANDLE]
        self.mutex = k.CreateMutexW(None, False, self.NAME + "-running")
        self.event = k.CreateEventW(None, True, False, self.NAME + "-hand-over")
        self.k32 = k
        if not (self.mutex and self.event):
            log(f"can't check for other windows (error {ctypes.get_last_error()})")

    def acquire(self, wait=0.0) -> bool:
        """True = this is the one. (Also when Windows can't tell: never block a login for that.)"""
        self._open()
        if self.mine or not (self.mutex and self.event):
            return True
        self.mine = self.k32.WaitForSingleObject(self.mutex, int(wait * 1000)) in (0, 0x80)   # 0x80: it crashed
        if self.mine:
            self.k32.ResetEvent(self.event)
        return self.mine

    def release(self):
        if self.mine:
            self.k32.ReleaseMutex(self.mutex)
            self.mine = False

    def ask(self, hand_over=True):
        if self.event:
            (self.k32.SetEvent if hand_over else self.k32.ResetEvent)(self.event)

    def asked(self) -> bool:
        return bool(self.mine and self.k32.WaitForSingleObject(self.event, 0) == 0)


ONE = OneCopy()


def only_one():
    """Another window is already connecting / watching: take over, or leave it alone."""
    if ONE.acquire():
        return
    log("another VPN Tool window is running")
    q = f"{fg(ACCENT)}?{RESET} VPN Tool is already running in another window. Take over here?"
    ans, end = "n", time.time() + 20
    while msvcrt and time.time() < end:
        out(f"\r{q} {fg(GREY)}(y / N · no in {int(end - time.time()) + 1}s){RESET}{CLR}", end="")
        if msvcrt.kbhit():
            ch = msvcrt.getwch().lower()
            if ch in ("y", "n", "\r", "\x1b"):
                ans = "y" if ch == "y" else "n"
                break
        if ONE.acquire():                                # closed meanwhile: nothing to ask
            out("\n")
            return
        time.sleep(0.1)
    out("\n")
    if ans != "y":
        say("Left the other window as it is.", GREY, GREEN)
        time.sleep(1.5)
        sys.exit(0)
    log("taking over from the other window")
    ONE.ask()
    t0 = time.time()
    try:
        while not ONE.acquire(0.2):
            hint = " - it finishes its login first" if time.time() - t0 > 3 else ""
            out(f"\r  {fg(GREY)}waiting for the other window{hint} · {int(time.time() - t0)}s · esc to cancel"
                f"{RESET}{CLR}", end="")
            if esc_pressed():
                raise KeyboardInterrupt
    except KeyboardInterrupt:
        ONE.ask(False)                                   # take the request back
        out("\n")
        raise
    out("\n")


# ---- failed logins with a code: remembered in the settings, so that a second window or a
#      restart of the tool doesn't start counting from zero
TOKEN_FAILS = []


def recent_token_fails():
    """Times of the failed logins with a code in the last hour (here and in other copies)."""
    saved = load_settings().get("token_fails") or []
    return sorted(t for t in {*TOKEN_FAILS, *saved} if abs(time.time() - t) < 3600)


def note_token_fails(count=1):
    TOKEN_FAILS.extend(time.time() + k / 1000 for k in range(count))      # all different: it's a set
    save_settings(token_fails=recent_token_fails())


def watch_loop(nif):
    """Stay open: re-check every WATCH_INTERVAL s, reconnect + re-route when needed.
    Returns True when you stopped it (Esc), False when it gave up."""
    global WATCHING
    WATCHING = True
    start_display_watch()
    say(f"Watching the VPN · checks every {WATCH_INTERVAL}s", WHITE, ACCENT)
    if not DASH:
        out()
    started = up_since = time.time()
    reconnects, next_check, tick = 0, time.time() + WATCH_INTERVAL, 0
    fails, offline = 0, False
    locked_wait = False
    down_since = time.time()
    state = "connected"
    warn = SESSION_WARN_MINUTES * 60
    renew_until, renewing = 0.0, False       # c pressed once: until when the second press counts
    retry_now = False                        # c pressed while waiting for the next try
    login_failed = False                     # ... or any other since the VPN went down
    recent_code = False                      # the last try failed after a code was sent
    dead = away = False                      # Ivanti's window didn't react / nobody was at the laptop

    def status():
        ending = state == "connected" and ses.left() is not None and ses.left() < warn
        taskbar("wait" if ending else "ok" if state == "connected" else "busy" if state == "reconnecting" else "wait")
        g = beat(tick)
        info = (f"{state} · up {fmt_dur(time.time() - up_since)}{ses.text()}" if state == "connected"
                else f"{state} · for {fmt_dur(time.time() - down_since)}")
        if reconnects:
            info += f" · {reconnects} reconnect{'s' if reconnects > 1 else ''}"
        if fails:
            n = f" {fails}/{WATCH_MAX_FAILS}" if fails < WATCH_MAX_FAILS else ""       # no end: no count
            info = f"{state} · retry{n} in {fmt_dur(max(0, next_check - time.time()))}"
        if state == "reconnecting":           # this line stands still during the attempt (the VPN line
            info = state + (f" · try {fails + 1}/{WATCH_MAX_FAILS}" if 0 < fails < WATCH_MAX_FAILS else "")   # has the timer)
        if DASH:
            DASH.set_row("Watch", GREEN if state == "connected" and not ending else YELLOW, info)
            DASH.idle = "watching"
            DASH.c_retries = state != "connected"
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

    def update_now():
        """u pressed twice: install it and carry on in the new version. Returns only if that failed."""
        ver = UPDATE.ver
        log(f"updating to v{ver} (you pressed u)")

        def show(text):
            if DASH:
                DASH.act = {"verb": "Updating", "detail": text, "row": "Update", "t0": t0}
        t0 = time.perf_counter()
        try:
            install_update(ver, show)
        except Exception as e:
            if DASH:
                DASH.act = None
            event(f"couldn't update: {update_problem(e)} - still on v{TOOL_VERSION}", RED)
            return
        show("restarting in this window")
        continue_in_new_version({"from": TOOL_VERSION, "to": ver, "up_since": up_since, "reconnects": reconnects,
                                 "end": ses.end, "approx": ses.approx})

    ses, ask_update = SessionTimer(), 0.0
    if RESUME:
        up_since, reconnects = RESUME.get("up_since", up_since), RESUME.get("reconnects", 0)
        event(f"v{RESUME['failed']} didn't start - back on v{TOOL_VERSION}, still watching" if RESUME.get("failed")
              else f"Updated v{RESUME.get('from')} → v{TOOL_VERSION} · still watching",
              RED if RESUME.get("failed") else GREEN)
    if RESUME.get("end", 0) and RESUME["end"] > time.time() and tunnel_adapter():
        ses.end, ses.approx = RESUME["end"], RESUME.get("approx", False)          # nothing to ask Ivanti
    elif tunnel_adapter():
        ses.connected(STATS.get("session_start"))

    while True:
        tick += 1
        status()
        if ONE.asked():
            event("another VPN Tool window took over - stopped watching here", GREY)
            if DASH:
                DASH.set_row("Watch", GREY, "stopped · another window took over")
                DASH.idle = ""
            return True
        key = msvcrt.getwch().lower() if (msvcrt and msvcrt.kbhit()) else ""
        UPDATE.tick()
        if UPDATE.ver and DASH and not DASH.act:
            DASH.set_row("Update", ACCENT, f"v{UPDATE.ver} is out · press u")
        if ask_update and (key in ("u", "\x1b", "n") or time.time() > ask_update or state != "connected"):
            yes, ask_update = key == "u" and state == "connected", 0.0
            if DASH:
                DASH.panel = DASH.bottom = None
            if yes:
                update_now()
                next_check = time.time()
            key = ""                                     # this esc means "later", not "stop"
        elif key == "u" and UPDATE.ver:
            if state == "connected":
                ask_update = time.time() + 60
                q = f"Update to v{UPDATE.ver} now? The VPN stays connected"
                if DASH:
                    DASH.panel = (f"new in v{UPDATE.ver}", UPDATE.notes or ["see CHANGELOG on GitHub"])
                    DASH.bottom = f"  {fg(ACCENT)}?{RESET} {q} {fg(GREY)}· u yes · esc later{RESET}"
                else:
                    event(f"{q} · u yes · esc later")
            elif DASH:
                DASH.flash = (f"{fg(YELLOW)}●{RESET} not while the VPN is down - press u once it's connected",
                              time.time() + 4)
        if key == "r" and DASH:
            DASH.redraw()
        if key == "t" and DASH:
            name = next_accent()
            DASH.flash = (f"{fg(ACCENT)}●{RESET} {fg(GREY)}colour: "
                          f"{'random at every start' if name == 'random' else name} · saved{RESET}", time.time() + 3)
        if key == "c" and STATS.get("suspended"):
            STATS["suspended"] = False
            event("reconnecting (you pressed c)", GREEN)
            next_check, renewing = time.time(), True      # said already: no "VPN dropped"
        elif state != "connected" and not STATS.get("suspended") and (
                key == "c" or (away and not (recent_code or locked_wait or offline) and idle_seconds() < 2)):
            # you're back: no reason to wait for the next try (not by itself after a failed code)
            event("trying again (you pressed c)" if key == "c" else "you're back - trying again", GREEN)
            fails, next_check, retry_now, away = 0, time.time(), True, False
        elif key == "c" and state == "connected":
            if time.time() < renew_until:                 # second press: do it
                renew_until = 0.0
                event("getting a new session (you pressed c)", GREEN)
                if DASH:
                    DASH.flash = None
                    DASH.act = {"verb": "Disconnecting", "detail": "disconnecting", "row": "VPN",
                                "t0": time.perf_counter()}
                renewing = disconnect_ivanti(ses.profile, ses.names)
                if DASH:
                    DASH.act = None
                if renewing:
                    next_check = time.time()
                else:
                    event("couldn't disconnect in Ivanti - the current session stays as it is", RED)
            else:
                renew_until = time.time() + 5
                q = "this disconnects the VPN for a moment · press c again to do it"
                if DASH:
                    DASH.flash = (f"{fg(YELLOW)}●{RESET} {q}", renew_until)
                else:
                    event(q)
        if key in ("\x1b", "\x03"):
            if not DASH:
                out("\r" + CLR, end="")
            say(f"Stopped watching after {fmt_dur(time.time() - started)}"
                f" · {reconnects} reconnect{'' if reconnects == 1 else 's'}.", GREY, GREY)
            if DASH:
                DASH.set_row("Watch", GREY, "stopped")
                DASH.idle = ""
            if load_settings().get("watch") and msvcrt:
                end = time.time() + 8
                q = f"{fg(ACCENT)}?{RESET} Watch automatically next time too?"
                keep = True
                while time.time() < end:
                    prompt_line(f"{q} {fg(GREY)}(Y / n · yes in {int(end - time.time()) + 1}s){RESET}")
                    if msvcrt.kbhit():
                        ch = msvcrt.getwch().lower()
                        if ch in ("y", "n", "\r"):
                            keep = ch != "n"
                            break
                    time.sleep(0.1)
                if not keep:
                    save_settings(watch=False)
                if DASH:
                    DASH.bottom = None
                event("watch automatically next time: " + ("yes" if keep else
                      "no - you'll be asked again"), GREEN if keep else GREY)
            return True
        if state != "connected" and idle_seconds() > 60:
            away = True
        if time.time() < next_check:
            time.sleep(0.12)
            continue
        next_check = time.time() + WATCH_INTERVAL
        try:
            if not tunnel_adapter() and STATS.get("suspended"):
                state = "suspended by you"
                if DASH:
                    DASH.set_row("VPN", YELLOW, "suspended · press Resume in Ivanti (or c here to reconnect)")
                continue                                  # your choice: don't reconnect
            if not tunnel_adapter():
                if DASH:
                    DASH.set_row("VPN", YELLOW, "down")
                # ---- VPN down: only try when the VPN server can actually be reached
                ok, why = reach_check(vpn_server_host())
                if DASH:
                    DASH.set_row("Internet", GREEN if ok else RED, "reachable" if ok else why)
                if not ok:
                    if not offline:
                        event(f"VPN down · {why} - waiting, won't try until it's back")
                        offline, down_since = True, time.time()
                    state = f"waiting · {why}"
                    continue                      # not a failed attempt: nothing was tried
                # ---- screen locked or off (lid closed): Ivanti can't be operated - wait
                why_not = screen_unavailable()
                if why_not:
                    if not locked_wait:
                        if not fails:
                            down_since = time.time()
                        event(f"VPN dropped while the screen is {why_not} - reconnecting when "
                              + ("you unlock" if why_not == "locked" else "the screen is back on"))
                        locked_wait = True
                    state = f"waiting · screen {why_not}"
                    if DASH:
                        DASH.set_row("VPN", YELLOW, "down · waiting for " +
                                     ("you to unlock" if why_not == "locked" else "the screen (lid closed?)"))
                    next_check = time.time() + 2          # notice the unlock quickly
                    continue                               # nothing tried: not a failure
                if locked_wait:
                    event("Screen is back - reconnecting", GREEN)
                    locked_wait = False
                elif offline:
                    event("Network is back - reconnecting", GREEN)
                    offline = False
                elif retry_now or dead:
                    pass                                   # said already
                else:
                    if not fails:
                        down_since = time.time()
                    ended = ses.left() is not None and ses.left() < 90
                    if fails >= WATCH_MAX_FAILS:
                        log(f"reconnect attempt {fails + 1}")
                    elif fails:
                        event(f"reconnect attempt {fails + 1}/{WATCH_MAX_FAILS}")
                    elif not renewing:
                        event("session limit reached" + (f" ({fmt_dur(ses.limit)})" if ses.limit else "") +
                              " - reconnecting" if ended
                              else "VPN dropped - reconnecting")
                    renewing = False
                by_you, retry_now, away, recent_code = retry_now, False, False, False
                state = "reconnecting"
                status()                                   # show it now, not after the attempt
                if DASH:
                    DASH.set_row("VPN", YELLOW, "down · reconnecting")
                tokens_before = STATS["tokens_sent"]
                STATS["locked_abort"] = STATS["window_dead"] = STATS["refused"] = False
                # network changed while the VPN was down (home Wi-Fi -> mobile data...): routes first
                with contextlib.suppress(Exception):
                    cur = next((i for i in internet_interfaces() if i.index == nif.index), None)
                    if cur is None or cur.gateway != nif.gateway:
                        now_on = f"{cur.alias} · {cur.gateway}" if cur else "another network"
                        event(f"network changed ({nif.alias} · {nif.gateway} → {now_on}) - updating routes")
                        nif = step_routes(prefer=nif, why="network changed") or nif
                        if DASH:
                            DASH.set_row("VPN", YELLOW, "down · reconnecting")
                    elif ROUTES_BEFORE_CONNECT:
                        _, d_, a_ = plan(nif, forward_table())
                        if d_ or a_:
                            nif = step_routes(prefer=nif, why="restoring routes before reconnecting") or nif
                if step_vpn(max_tries=WATCH_TOKEN_TRIES, offline_wait=0):
                    new = step_routes(prefer=nif)
                    if new:
                        nif = new
                        step_check(nif)
                    reconnects += 1
                    fails, dead, login_failed = 0, False, False
                    event(f"Back online after {fmt_dur(time.time() - down_since)}", GREEN)
                    up_since, state = time.time(), "connected"
                    ses.connected(STATS.get("session_start"))
                    continue

                # ---- you suspended it in Ivanti: not a failure, just wait
                if STATS.get("suspended"):
                    if DASH:                               # it wasn't a drop after all: one line is enough
                        DASH.unsay("VPN dropped", "session limit reached", "reconnect attempt", "VPN: suspended")
                    event("suspended by you - press Resume in Ivanti, or c here to reconnect")
                    state = "suspended by you"
                    continue

                # ---- locked in the middle of reconnecting: not a failure, wait for unlock
                if STATS.get("locked_abort") or screen_unavailable():
                    if STATS["tokens_sent"] > tokens_before:
                        note_token_fails()                # a code was used: still counts for safety
                    why_not = screen_unavailable() or "locked"
                    event(f"Screen {why_not} while reconnecting - trying again when it's back")
                    locked_wait, state = True, f"waiting · screen {why_not}"
                    next_check = time.time() + 2
                    continue

                # ---- Ivanti's window didn't react, so no login was started: not a failure
                if STATS.get("window_dead") and STATS["tokens_sent"] == tokens_before:
                    if DASH:
                        DASH.unsay("VPN: Ivanti's window")
                        DASH.set_row("VPN", YELLOW, "down · Ivanti's window doesn't react")
                    if not dead or by_you:
                        event("Ivanti's window doesn't react (lid closed?) - trying again when you're back, "
                              f"and every {fmt_dur(WATCH_DEAD_RETRY)}")
                    log(f"screen signals: {_DISPLAY['signals']}, idle {idle_seconds():.0f}s")
                    dead, state, next_check = True, "waiting · Ivanti doesn't react", time.time() + WATCH_DEAD_RETRY
                    away = idle_seconds() > 60
                    continue

                # ---- failed: protect the account before trying again
                if DASH:
                    DASH.set_row("VPN", RED, "not connected")
                fails += 1
                no_secret = False
                with contextlib.suppress(Exception):
                    no_secret = not totp_secret()
                state = "disconnected"
                recent_code = STATS["tokens_sent"] > tokens_before or bool(STATS.get("refused"))
                login_failed = login_failed or recent_code
                if recent_code:
                    note_token_fails()
                token_fails = recent_token_fails()
                if no_secret:
                    stop_reason = "no TOTP secret saved - run  vpn setup"
                elif len(token_fails) >= WATCH_MAX_TOKEN_FAILS:
                    stop_reason = (f"{len(token_fails)} logins failed within an hour - "
                                   "stopped so your account doesn't get locked")
                elif fails >= WATCH_MAX_FAILS and login_failed:
                    stop_reason = f"{fails} reconnects failed in a row"
                elif fails >= WATCH_MAX_FAILS:           # no login was sent, so there's no risk in going on
                    if fails > WATCH_MAX_FAILS and DASH:
                        DASH.unsay("VPN: ", last=1)      # the same again: one line is enough
                    if fails == WATCH_MAX_FAILS:
                        event(f"{fails} tries failed, the server may be down - going on every "
                              f"{fmt_dur(WATCH_SLOW_RETRY)}, or press c", RED)
                    next_check = time.time() + WATCH_SLOW_RETRY
                    continue
                else:
                    wait = WATCH_BACKOFF[min(fails - 1, len(WATCH_BACKOFF) - 1)]
                    event(f"Reconnect failed - next try in {fmt_dur(wait)}, or press c", RED)
                    next_check = time.time() + wait
                    continue
                out("\a", end="")                         # beep
                event(f"Stopped watching: {stop_reason}.", RED)
                say("Check the VPN manually, then run  vpn watch  again.", GREY, GREY)
                if DASH:
                    DASH.set_row("Watch", RED, "stopped - " + stop_reason)
                    DASH.idle = ""
                taskbar("error")
                return False

            # ---- VPN up (Ivanti may have reconnected by itself): keep the line true
            if DASH and not DASH.rows.get("VPN", (None, ""))[1].lower().startswith(("connected", "already")):
                DASH.set_row("VPN", GREEN, f"Connected · {tunnel_adapter()}")
                up_since, state, fails, dead, login_failed = time.time(), "connected", 0, False, False
                if STATS.get("suspended"):
                    STATS["suspended"] = False
                    event("Resumed", GREEN)
                    ses.resumed()
                else:
                    ses.connected()                       # same session or a new one? ask Ivanti
            ses.tick()
            if ses.left() is not None and 0 < ses.left() < warn and not ses.warned:
                ses.warned = True
                event(f"the server ends this session in {fmt_dur(ses.left())} - press c for a new one now")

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
            if state != "connected":                      # never hurry from one login to the next
                next_check = max(next_check, time.time() + WATCH_BACKOFF[1])


def finish(ok: bool, started: float, summary: str, watch_nif=None, watch=False):
    took = time.perf_counter() - started
    say(summary, WHITE if ok else RED, GREEN if ok else RED)
    if not DASH:
        out()
    kept = False
    watching = ok and watch_nif is not None and (watch or ask_watch())
    if UPDATE.ver and not watching:
        say(f"Update available: v{UPDATE.ver} - run  vpn update", WHITE, ACCENT)
    if watching:
        if watch_loop(watch_nif) is False:
            ok, kept = False, True                    # gave up: stay open so you can read why
        took = time.perf_counter() - started
    if not ok:
        kept = True                                   # failed: stay open so you can read why
    ONE.release()                                     # only waiting for a key now: others may start
    taskbar("ok" if ok else "error")
    end = 0 if kept else time.time() + FINAL_DELAY_SECONDS
    while time.time() < end:
        left = int(end - time.time()) + 1
        prompt_line(f"{fg(GREY)}  {fmt_dur(took)} · closing in {left}s · any key to keep open{RESET}")
        if key_pressed():
            kept = True
            break
        time.sleep(0.1)
    if kept and msvcrt:
        with contextlib.suppress(Exception):
            while msvcrt.kbhit():
                msvcrt.getwch()                       # ignore keys pressed earlier
        prompt_line(f"{fg(GREY)}  {fmt_dur(took)} · press any key to exit{RESET}")
        msvcrt.getwch()
    stop_dash()
    out(CURSOR_SHOW if VT else "")
    taskbar("off")                                   # os._exit skips atexit
    os._exit(0 if ok or own_window() else 1)       # Win+R window: 0, so the tab just closes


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


class _GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16),
                ("d", ctypes.c_ubyte * 8)]


class MIB_IF_ROW2(ctypes.Structure):                 # netioapi.h, 1352 bytes on x64
    _fields_ = [("InterfaceLuid", ctypes.c_uint64), ("InterfaceIndex", ctypes.c_uint32),
                ("InterfaceGuid", _GUID), ("Alias", ctypes.c_wchar * 257),
                ("Description", ctypes.c_wchar * 257), ("PhysicalAddressLength", ctypes.c_uint32),
                ("PhysicalAddress", ctypes.c_ubyte * 32), ("PermanentPhysicalAddress", ctypes.c_ubyte * 32),
                ("Mtu", ctypes.c_uint32), ("Type", ctypes.c_uint32), ("TunnelType", ctypes.c_uint32),
                ("MediaType", ctypes.c_uint32), ("PhysicalMediumType", ctypes.c_uint32),
                ("AccessType", ctypes.c_uint32), ("DirectionType", ctypes.c_uint32),
                ("Flags", ctypes.c_ubyte), ("OperStatus", ctypes.c_uint32), ("AdminStatus", ctypes.c_uint32),
                ("MediaConnectState", ctypes.c_uint32), ("NetworkGuid", _GUID),
                ("ConnectionType", ctypes.c_uint32), ("TransmitLinkSpeed", ctypes.c_uint64),
                ("ReceiveLinkSpeed", ctypes.c_uint64)] + [(f"_c{i}", ctypes.c_uint64) for i in range(18)]


class AdaptersStuck(StepFailed):
    """Windows doesn't answer the network adapter list (a network driver is stuck)."""


class _If:
    """One adapter, with the fields the tool uses (same names as the old MIB_IFROW)."""
    def __init__(self, index, typ, up, descr):
        self.dwIndex, self.dwType, self.descr = index, typ, descr
        self.dwOperStatus = IF_OPER_OPERATIONAL if up else 0


def _adapters_v2():
    """GetIfTable2Ex without statistics: doesn't ask each driver for traffic counters,
    which is what hangs when one network driver is stuck."""
    tbl = ctypes.c_void_p()
    rc = iphlpapi.GetIfTable2Ex(2, ctypes.byref(tbl))   # MibIfTableNormalWithoutStatistics
    if rc != NO_ERROR:
        raise OSError(f"GetIfTable2Ex failed with {rc}")
    try:
        n = ctypes.cast(tbl, ctypes.POINTER(ctypes.c_uint32)).contents.value
        rows = (MIB_IF_ROW2 * n).from_address(tbl.value + 8)
        return [_If(r.InterfaceIndex, r.Type, r.OperStatus == 1, r.Description) for r in rows]
    finally:
        iphlpapi.FreeMibTable(tbl)


def _adapters_v1():
    out_ = []
    for r in _read_table(iphlpapi.GetIfTable, MIB_IFROW):
        raw = bytes(r.bDescr[: min(r.dwDescrLen, 256)])
        d = raw.split(b"\x00")[0].decode("mbcs", errors="replace").strip()
        out_.append(_If(r.dwIndex, r.dwType, r.dwOperStatus in (IF_OPER_CONNECTED, IF_OPER_OPERATIONAL), d))
    return out_


_ADAPTERS = {"t": 0.0, "rows": None, "busy": None}


def adapters(max_age=1.0, timeout=10):
    """The adapter list, with a time limit: a stuck network driver can make Windows
    hang on this forever - then we say so instead of hanging with it."""
    if _ADAPTERS["rows"] is not None and time.time() - _ADAPTERS["t"] < max_age:
        return _ADAPTERS["rows"]
    busy = _ADAPTERS["busy"]
    if busy is not None and busy.is_alive():
        raise AdaptersStuck("Windows still isn't answering the network adapter list")
    res = {}

    def work():
        try:
            try:
                res["v"] = _adapters_v2()
            except (AttributeError, OSError):
                res["v"] = _adapters_v1()            # older Windows
        except Exception as e:
            res["e"] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        _ADAPTERS["busy"] = t
        log(f"network adapter list: no answer from Windows in {timeout}s")
        raise AdaptersStuck("Windows isn't answering the network adapter list - a network driver "
                            "seems stuck (often a VPN or virtual adapter). Restart the PC; if it "
                            "keeps happening, update the network / VPN drivers")
    if "e" in res:
        raise res["e"]
    _ADAPTERS.update(t=time.time(), rows=res["v"])
    return res["v"]


def if_table():
    return adapters()


def if_row(index: int):
    r = next((a for a in adapters() if a.dwIndex == index), None)
    if r is None:
        raise OSError(f"no adapter with index {index}")
    return r


def if_descr(r) -> str:
    if hasattr(r, "descr"):
        return r.descr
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


_LAST_TUNNEL = [None]


def tunnel_adapter(strict=False):
    """Description of the Ivanti adapter if it is up, else None.
    If Windows doesn't answer: strict -> raise AdaptersStuck, else the last known answer."""
    try:
        found = None
        for r in if_table():
            d = if_descr(r)
            if re.search(ADAPTER_MATCH, d, re.I) and r.dwOperStatus in (IF_OPER_CONNECTED, IF_OPER_OPERATIONAL):
                found = re.sub(r"-\w+ .*$", "", d)   # drop filter-driver suffixes
                break
        _LAST_TUNNEL[0] = found
        return found
    except AdaptersStuck:
        if strict:
            raise
        return _LAST_TUNNEL[0]
    except Exception:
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


def totp_secret(timeout=20):
    """The saved TOTP secret (Windows Credential Manager). Raises TimeoutError if
    Credential Manager doesn't answer, instead of hanging forever."""
    res = {}

    def work():
        try:
            import keyring
            res["v"] = keyring.get_password(KEYRING_SERVICE, "totp")
        except Exception as e:
            res["e"] = e
    log("reading TOTP secret (Credential Manager)")
    t0 = time.perf_counter()
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        log(f"Credential Manager didn't answer in {timeout}s")
        raise TimeoutError("Windows Credential Manager didn't answer")
    log(f"TOTP secret {'found' if res.get('v') else 'not saved' if 'e' not in res else 'error: ' + str(res['e'])}"
        f" ({time.perf_counter() - t0:.1f}s)")
    if "e" in res:
        raise res["e"]
    return res.get("v")


def is_refusal(text) -> bool:
    return any(w in text.lower() for w in ("token", "credential", "authentic", "password", "denied", "locked"))


class ClockCheck:
    """Is the PC clock right? The codes depend on it, and wrong codes lead to a locked account.
    Compares with the time that web servers put in every answer."""
    HOSTS = ("www.google.com", "www.cloudflare.com", "github.com")

    def __init__(self):
        self.off, self.thread = None, None               # seconds the PC is ahead; None = not known

    def start(self):
        """In the background, while Ivanti is connecting."""
        self.off = None
        self.thread = threading.Thread(target=self._measure, daemon=True)
        self.thread.start()

    def result(self, wait=4.0):
        if self.thread:
            self.thread.join(wait)
        return self.off

    @staticmethod
    def ask(host):
        import http.client
        from email.utils import parsedate_to_datetime
        c = http.client.HTTPConnection(host, 80, timeout=3)          # not https: that fails with a wrong clock
        try:
            t0 = time.time()
            c.request("HEAD", "/")
            there = parsedate_to_datetime(c.getresponse().getheader("Date")).timestamp() + 0.5
            return (t0 + time.time()) / 2 - there
        finally:
            c.close()

    def _measure(self):
        found = []

        def one(host):
            with contextlib.suppress(Exception):
                found.append(self.ask(host))
        ts = [threading.Thread(target=one, args=(h,), daemon=True) for h in self.HOSTS]
        for t in ts:
            t.start()
        for t in ts:
            t.join(3.5)
        found.sort()
        # two servers have to agree: one alone may be wrong
        agree = next(((a + b) / 2 for a, b in zip(found, found[1:]) if b - a < 5), None)
        if agree is not None:
            log(f"PC clock: {agree:+.0f}s")
        self.off = agree


CLOCK = ClockCheck()


def fresh_code(secret, last, step):
    import pyotp
    off = CLOCK.result()
    if off is not None and abs(off) > CLOCK_MAX_OFF:
        raise StepFailed(f"your PC clock is {fmt_dur(abs(off))} {'ahead' if off > 0 else 'behind'}, codes would be "
                         "rejected - no code sent. In Windows: Settings > Time & language > Date & time > Sync now")
    totp = pyotp.TOTP(secret)
    while True:
        left = totp.interval - (time.time() % totp.interval)
        code, period = totp.now(), int(time.time() // totp.interval)      # one code per period
        if left >= TOTP_MIN_LEFT and code not in (last, STATS.get("last_code")) and \
                period != load_settings().get("last_code_period"):
            STATS["last_code"] = code            # also across connects: a repeated code is rejected
            save_settings(last_code_period=period)     # ... and across windows (not the code itself)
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


def move_file(src, dst, patience=3.0):
    """os.replace, but patient: virus scanners and OneDrive open a new file for a moment, and
    Windows says "access denied" meanwhile."""
    end = time.monotonic() + patience
    while True:
        try:
            return os.replace(src, dst)
        except PermissionError:
            if time.monotonic() >= end:
                raise
        time.sleep(0.05)


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


SAVING = threading.Lock()


def save_settings(**kw):
    with SAVING, contextlib.suppress(OSError):           # one thread at a time
        data = load_settings()
        data.update(kw)
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        tmp = f"{SETTINGS_FILE}.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        try:
            move_file(tmp, SETTINGS_FILE, 1)             # in one go: nobody ever reads half a file
        except OSError:
            os.remove(tmp)
            raise


# ------------------------------------------------- your settings: config.txt ---
def _opt_nets(text, problem):
    nets = []
    for k, part in enumerate(re.split(r"[,;\s]+", text.strip(" ,;")), 1):
        try:
            n = ipaddress.ip_network(part, strict=False)
        except ValueError:
            problem(f"entry {k} isn't a network like 203.0.113.0/24 - skipped")
            continue
        if n.version != 4 or n.prefixlen < 8:
            problem(f"entry {k} " + ("is IPv6" if n.version != 4 else "is too big (at most a /8)") + " - skipped")
        else:
            nets.append(str(n))
    return nets


def _opt_number(low, high):
    def parse(text, problem):
        if re.fullmatch(r"\d{1,6}", text) and low <= int(text) <= high:
            return int(text)
        problem(f"needs a whole number from {low} to {high}")
    return parse


def _opt_word(*words):
    def parse(text, problem):
        if text.lower() in words:
            return text.lower()
        problem("needs " + " or ".join(words))
    parse.choices = words
    return parse


def _opt_yes(text, problem):
    if text.lower() in ("yes", "no", "true", "false", "on", "off", "1", "0"):
        return text.lower() in ("yes", "true", "on", "1")
    problem("needs yes or no")


_opt_yes.choices = ("yes", "no")


def _opt_proxy(text, problem):
    if re.fullmatch(r"https?://\S+", text):
        return text
    problem("needs an address like http://proxy.company.com:8080")


# name in config.txt, the constant it sets, how to read it, example (if it has no default), explanation
OPTIONS = [
    ("keep_on_vpn", "KEEP_ON_VPN", _opt_nets, "203.0.113.0/24, 198.51.100.7",
     "Company PUBLIC addresses that must go through the VPN, separated by commas\n"
     "(Private ones - 10.x, 172.16-31.x, 192.168.x - always do.)"),
    ("watch_interval", "WATCH_INTERVAL", _opt_number(5, 300), "", "Seconds between checks while watching (5 - 300)."),
    ("session_warn_minutes", "SESSION_WARN_MINUTES", _opt_number(1, 60), "",
     "Warn this many minutes before the server ends the session (1 - 60)."),
    ("on_existing_session", "ON_EXISTING_SESSION", _opt_word("replace", "keep"), "",
     "Ivanti says 'Session already running': replace = end the old one and connect, keep = cancel."),
    ("ivanti_ui", "IVANTI_UI", _opt_word("auto", "classic", "newux"), "",
     "Which Ivanti look to expect: auto, classic or newux. Only if auto gets it wrong."),
    ("routes_before_connect", "ROUTES_BEFORE_CONNECT", _opt_yes, "",
     "Add the routes before connecting, so the internet has no gap (yes / no)."),
    ("minimize_ivanti", "MINIMIZE_IVANTI", _opt_yes, "", "Minimize Ivanti's window once connected (yes / no)."),
    ("focus_guard", "FOCUS_GUARD", _opt_yes, "", "Give the keyboard back when Ivanti grabs it (yes / no)."),
    ("proxy", "PROXY", _opt_proxy, "http://proxy.company.com:8080",
     "Proxy for updates and the first-run installation. The VPN itself doesn't use it."),
    ("test_versions", "TEST_VERSIONS", _opt_yes, "",
     "Get every new version at once, also those still being tested (yes / no). Most people want no: "
     "fewer updates, and only tried ones."),
]
DEFAULTS = {const: globals()[const] for _, const, *_ in OPTIONS}
CONFIG_PROBLEMS = []


def config_file_text() -> str:
    """config.txt as it is ("" = there is none); Notepad may have saved it in any encoding."""
    try:
        with open(CONFIG_FILE, "rb") as f:
            raw = f.read()
    except OSError:
        return ""
    try:
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    return "\n".join(text.splitlines())


def read_config(text=None):
    """({constant: value}, [problems]). A line that can't be used is reported and its default stays."""
    text = config_file_text() if text is None else text
    known = {name: (const, parse) for name, const, parse, _, _ in OPTIONS}
    values, problems = {}, []
    for n, line in enumerate(text.splitlines(), 1):
        line = re.sub(r"(^|\s)#.*", "", line).strip()
        if not line:
            continue
        name, eq, val = (x.strip() for x in line.partition("="))
        name = name.lower()
        if not eq or name not in known:
            what = f"unknown setting '{name}'" if eq and re.fullmatch(r"\w{1,40}", name) else "not like  name = value"
            problems.append(f"line {n}: {what}")
            continue
        const, parse = known[name]
        val = val.strip("\"'").strip()
        if not val:
            continue                                     # empty = default
        got = parse(val, lambda why, n=n, name=name: problems.append(f"line {n}: {name} {why}"))
        if got is not None and got != []:
            values[const] = got
    return values, problems


def apply_config():
    """config.txt over the defaults in this file."""
    values, CONFIG_PROBLEMS[:] = read_config()
    globals().update({**DEFAULTS, **values})


def as_text(value) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return ", ".join(value) if isinstance(value, list) else str(value)


def config_with(text, name, value) -> str:
    """config.txt with one setting changed (value "" = back to its default). All other lines stay."""
    if not text.strip():
        text = "# VPN Tool settings - change them with  vpn config\n"
    lines, at = text.splitlines(), None
    for active in (True, False):                         # your line, or else the commented one
        mine = [k for k, x in enumerate(lines)
                if re.match(rf"\s*{'' if active else '#'}\s*{name}\s*=", x, re.I)]
        if mine:
            at = mine[0]
            lines = [x for k, x in enumerate(lines) if k not in mine]
            break
    if value:
        lines.insert(len(lines) if at is None else at, f"{name} = {value}")
    return "\n".join(lines) + "\n"


def save_option(name, value):
    """Write one setting to config.txt; OSError if that's not possible."""
    text = config_with(config_file_text(), name, value)
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    tmp = CONFIG_FILE + ".new"
    with open(tmp, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(text)
    move_file(tmp, CONFIG_FILE)


def pip_args():
    return PIP_EXTRA_ARGS + (["--proxy", PROXY] if PROXY else [])


def apply_saved_accent():
    """Use the colour picked with t, unless ACCENT_NAME fixes one."""
    global ACCENT
    if ACCENT_NAME not in ACCENTS:
        ACCENT = ACCENTS.get(load_settings().get("accent"), ACCENT)


def next_accent() -> str:
    """Switch to the next colour (after the last one: random at every start) and remember it."""
    global ACCENT
    names, saved = list(ACCENTS), load_settings().get("accent")
    if saved == names[-1]:
        name = "random"                          # any colour but this one and the one that comes next
        ACCENT = random.choice([ACCENTS[n] for n in names[1:-1]])
    elif saved == "random":
        name = names[0]
        ACCENT = ACCENTS[name] if ACCENT != ACCENTS[name] else ACCENTS[(name := names[1])]
    else:                                        # nothing saved yet: the one after what you see
        shown = next((n for n in names if ACCENTS[n] == ACCENT), names[-1])
        name = names[(names.index(shown) + 1) % len(names)]
        ACCENT = ACCENTS[name]
    save_settings(accent=name)
    return name


def pick_profile(s: Step, force=False):
    """Return (profile name or None, all names). Asks once, then remembers."""
    profs = ivanti_profiles()
    names = [n for n, _ in profs]
    saved = load_settings().get("profile")
    if not profs:
        return saved, []                       # unknown list: single-profile behaviour
    if len(profs) == 1 and not force:
        return names[0], names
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


def ensure_secret():
    """Ask for the TOTP secret up front if none is saved - also when the VPN is already
    connected, so a later reconnect (watch mode) never stops to ask."""
    s = Step("Setup", "TOTP secret", "Checking")
    s.update("reading the TOTP secret from Windows Credential Manager")
    try:
        if totp_secret():
            if DASH:
                s.done, DASH.act = True, None
            else:
                s.ok("TOTP secret found")
            return
    except Exception as e:
        s.fail(f"can't read Credential Manager: {e}")
        return
    s.verb = "Waiting"
    try:
        ask_secret(s)
        s.ok("TOTP secret saved")
    except StepFailed as e:
        s.fail(str(e))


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

UI_POLL = 0.25              # seconds between passes while connecting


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
        t0 = time.perf_counter()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from pywinauto.uia_defines import IUIA
        _IUIA = IUIA()
        log(f"UI automation loaded in {time.perf_counter() - t0:.1f}s")
        _CT_NAMES = dict(getattr(_IUIA, "known_control_type_ids", {}) or
                         {v: k for k, v in getattr(_IUIA, "known_control_types", {}).items()})
    return _IUIA


def wrap_hwnd(hwnd):
    from pywinauto.uia_element_info import UIAElementInfo
    from pywinauto.controls.uiawrapper import UIAWrapper
    return UIAWrapper(UIAElementInfo(hwnd))


_SNAP = {"slow_noted": False}
_CLASSIC_ERRS = set()


def snapshot(hwnd):
    """All controls of a window in one cached call (falls back to the slow walk)."""
    t0 = time.perf_counter()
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
        ms = (time.perf_counter() - t0) * 1000
        if ms > 1000:
            log(f"slow read of the Ivanti window: {ms:.0f} ms ({len(res)} controls)")
        return res
    except Exception as e:
        if not _SNAP["slow_noted"]:
            _SNAP["slow_noted"] = True
            log(f"fast read of the Ivanti window failed ({type(e).__name__}: {e}) - using the slow walk")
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
        log(f"slow walk took {(time.perf_counter() - t0) * 1000:.0f} ms ({len(res)} controls)")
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
    t0 = time.perf_counter()
    w = ctl.wrap()
    for how in ("invoke", "select", "toggle"):
        with contextlib.suppress(Exception):
            getattr(w, how)()
            log(f"pressed '{ctl.name}' ({how}, {(time.perf_counter() - t0) * 1000:.0f} ms)")
            return True
    pos = wintypes.POINT()
    with contextlib.suppress(Exception):
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pos))
    try:
        w.click_input()
        log(f"clicked '{ctl.name}' with the mouse (no other way to press it)")
        return True
    except Exception:
        return False
    finally:
        with contextlib.suppress(Exception):
            ctypes.windll.user32.SetCursorPos(pos.x, pos.y)   # pointer back where you left it


class Busy(Exception):
    """Can't click right now: you're using the laptop, or something covers the button.
    `wait`: seconds until it's worth trying again."""

    def __init__(self, text="", wait=0):
        super().__init__(text)
        self.wait = wait


READ_IDLE = 30               # the session time is only read with the mouse after this many idle seconds
_READING = {"on": False, "clicked": False}


def _click_if_visible(ctl, hwnd):
    """A real click, only if that spot really shows Ivanti (never into a window covering it).
    If it's covered, Ivanti comes to the front for the click and goes back behind afterwards."""
    if _READING["on"]:                                           # only nice to have: never while you type
        if idle_seconds() < READ_IDLE and not _READING["clicked"]:
            raise Busy
        _READING["clicked"] = True
    u32 = ctypes.windll.user32
    x, y = (ctl.rect[0] + ctl.rect[2]) // 2, ctl.center_y()
    u32.WindowFromPoint.argtypes, u32.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    u32.GetAncestor.argtypes, u32.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    u32.GetForegroundWindow.restype = wintypes.HWND
    u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
    keep = 0x1 | 0x2 | 0x10                                      # same size, same place, don't activate

    def shows_ivanti():
        return u32.GetAncestor(u32.WindowFromPoint(wintypes.POINT(x, y)) or 0, 2) == hwnd    # GA_ROOT

    mine, raised = u32.GetForegroundWindow(), not shows_ivanti()
    pos = wintypes.POINT()
    u32.GetCursorPos(ctypes.byref(pos))
    try:
        if raised:
            u32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, keep)          # HWND_TOPMOST
            time.sleep(0.2)
            if not shows_ivanti():
                raise Busy("covered by another window", wait=60)
        u32.SetCursorPos(x, y)
        u32.mouse_event(2, 0, 0, 0, 0)
        u32.mouse_event(4, 0, 0, 0, 0)
        time.sleep(0.05)
    finally:
        u32.SetCursorPos(pos.x, pos.y)
        if raised:
            time.sleep(0.15)                                     # let the click arrive first
            u32.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, keep)          # HWND_NOTOPMOST
        if mine and mine != hwnd:                                # the click gave Ivanti the keyboard
            if not raised:
                time.sleep(0.15)
            u32.SetForegroundWindow(mine)
            if raised:
                u32.SetWindowPos(hwnd, mine, 0, 0, 0, 0, keep)                   # right behind your window


def _space_key(w, hwnd):
    """Press Space on a New-UX control with a message sent to Ivanti only. Only if that control
    itself has the focus: on another one, Space could mean Disconnect."""
    el = w.element_info.element
    if not el.CurrentHasKeyboardFocus:
        el.SetFocus()
        time.sleep(0.1)
        if not el.CurrentHasKeyboardFocus:
            raise RuntimeError("no focus")
    u32 = ctypes.windll.user32
    u32.FindWindowExW.argtypes, u32.FindWindowExW.restype = \
        [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR], wintypes.HWND
    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    core = u32.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None)
    if not core:
        raise RuntimeError("no inner window")
    u32.PostMessageW(core, 0x100, 0x20, 0x00390001)              # WM_KEYDOWN / UP
    u32.PostMessageW(core, 0x101, 0x20, 0xC0390001 - (1 << 32))


def idle_seconds() -> float:
    """How long you haven't touched mouse or keyboard."""
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    try:
        ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info))
        return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000
    except Exception:
        return 999.0


def act(ctl, how, hwnd=0) -> bool:
    """Operate a control in one specific way. True = accepted (not: that it did something)."""
    try:
        w = ctl.wrap()
        if how == "invoke":
            w.iface_invoke.Invoke()
        elif how == "expand":
            w.iface_expand_collapse.Expand()
        elif how == "toggle":
            w.iface_toggle.Toggle()
        elif how == "default action":
            from pywinauto.uia_defines import get_elem_interface
            get_elem_interface(w.element_info.element, "LegacyIAccessible").DoDefaultAction()
        elif how == "space key":
            _space_key(w, hwnd)
        else:
            _click_if_visible(ctl, hwnd)
        return True
    except Busy:
        raise
    except Exception as e:
        log(f"'{ctl.name}': {how} not possible ({type(e).__name__}: {str(e)[:80]})")
        return False


WAYS = ("invoke", "expand", "toggle", "default action", "space key")
_WAY = {}                                      # control -> the way that worked


def best_way(name):
    return _WAY.get(name) or (load_settings().get("ways") or {}).get(name)


def nx_operate(hwnd, name, find, opened, mouse=False):
    """Press a New-UX control and check that it did something - Ivanti accepts some kinds of
    press without reacting. Remembers what worked. Returns the new snapshot, or None."""
    best = best_way(name)
    ways = sorted(WAYS + (("click",) if mouse else ()), key=lambda w: w != best)
    if mouse and best == "click":                            # the others are known not to work
        ways = ["click"]
    for how in ways:
        ctl, until = find(snapshot(hwnd)), time.time() + 1.5
        while not ctl and time.time() < until:               # the panel is still moving
            time.sleep(0.25)
            ctl = find(snapshot(hwnd))
        if not ctl:
            log(f"'{name}' isn't there")
            return None
        if not act(ctl, how, hwnd):
            continue
        until = time.time() + 1.5
        while time.time() < until:
            time.sleep(0.25)
            snap = snapshot(hwnd)
            if opened([c.name for c in snap if c.ctype == "Text"]):
                log(f"opened '{name}' ({how})")
                if how != best:                              # start with this one next time
                    _WAY[name] = how
                    save_settings(ways={**(load_settings().get("ways") or {}), name: how})
                return snap
        log(f"'{name}': {how} was accepted but nothing opened")
    if best:                                                 # stopped working: try them all next time
        _WAY.pop(name, None)
        save_settings(ways={k: v for k, v in (load_settings().get("ways") or {}).items() if k != name})
    return None


def nx_unfold(hwnd, name, opened, mouse=False):
    """Open the section `name` of the details panel."""
    return nx_operate(hwnd, name, lambda snap: s_find(snap, "Button", name), opened, mouse)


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
    """(name, status) shown in the 'Connection Details' panel, or (None, None).
    Handles all layouts seen so far: 'Status, Connected' in one text, or 'Status' then
    'Connected' - sometimes with each label listed twice."""
    texts = [c.name.strip() for c in snap if c.ctype == "Text"]
    if "Connection Details" not in texts:
        return None, None

    def after(label):
        for k, t in enumerate(texts):
            if t == label:
                nxt = next((x for x in texts[k + 1:] if x and x != label), None)
                if nxt:
                    return nxt
        return None

    status = next((t[8:].strip().lower() for t in texts if t.lower().startswith("status, ")), None)
    if status is None:
        v = after("Status")
        status = v.lower() if v else None
    return after("Name"), status


def nx_show_name(hwnd, snap) -> bool:
    """With 'Advanced Details' open the panel hides the connection's name: open
    'Connection Information' again. True if that was needed and worked."""
    texts = [c.name for c in snap if c.ctype == "Text"]
    if "Connection Details" not in texts or "Name" in texts or \
            not s_find(snap, "Button", "Connection Information"):
        return False
    return nx_unfold(hwnd, "Connection Information", lambda t: "Name" in t) is not None


def nx_open_details(hwnd, profile, names, step) -> bool:
    """Open `profile`'s details panel: its ⋮ menu → Connection Details."""
    snap = snapshot(hwnd)
    groups = [c for c in snap if c.ctype == "Group" and c.name.startswith("Connection Name ")]
    if not groups:
        return False                                     # list not drawn yet - look again
    if profile:
        grp = next((g for g in groups
                    if g.name[len("Connection Name "):].strip() == profile.strip()), None)
    else:
        if len(groups) > 1:
            raise StepFailed("several Ivanti connections - run  vpn profile  to pick one")
        grp = groups[0] if groups else None
    if not grp:
        # Ivanti may still be filling its list (just started / restarted): give it 20s
        first = nx_open_details.missing_since = getattr(nx_open_details, "missing_since", 0) or time.time()
        if time.time() - first < 20:
            step.update(f"waiting for '{profile}' to appear in the Ivanti list")
            return False
        names_seen = ", ".join(g.name[len("Connection Name "):] for g in groups) or "none"
        raise StepFailed(f"can't find '{profile}' in the Ivanti list (it shows: {names_seen}) - "
                         "run  vpn profile  to pick one")
    nx_open_details.missing_since = 0
    l, t, r, b = grp.rect
    menu = next((c for c in snap if c.ctype == "Button" and c.name == "Connection Menu"
                 and l <= (c.rect[0] + c.rect[2]) // 2 <= r and t <= c.center_y() <= b), None)
    if not press(menu):
        return False
    return nx_operate(hwnd, "Connection Details", lambda snap: next(
        (c for c in snap if c.name == "Connection Details" and c.ctype in ("Custom", "MenuItem")), None),
        lambda texts: "Name" in texts or "Session time remaining" in texts, mouse=True) is not None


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
    restarts = error_retries = sess_tries = 0
    creds_noted = unfolded = False
    t_start = last_progress = last_window_seen = time.time()
    end = time.time() + CONNECT_TIMEOUT
    last_page, errors_logged, connect_presses, pressed_at = None, set(), 0, 0.0

    def page_of(snap, texts):
        """A short name for what Ivanti shows - logged when it changes."""
        if "session already running" in " ".join(texts).lower():
            return "old session"
        if "Select a Session" in texts:
            return "select a session"
        if s_find(snap, "Button", "Retry"):
            return "error + Retry: " + next((t for t in texts if re.search(r"\(\d{3,5}\)", t)), "?")
        if "Pre Sign-In Notification" in texts:
            return "pre sign-in (Proceed)"
        if "Sign In" in texts:
            if any(c.ctype == "Edit" and c.name == "Username" for c in snap):
                return "sign in: username/password"
            return "sign in: token" if any(c.ctype == "Edit" and c.name.lower().startswith(
                "please enter your secondary token") for c in snap) else "sign in: (no token box yet)"
        name, status = nx_details(snap)
        return f"details: {name} · {status}" if name else "connection list"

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
        if WATCHING and screen_unavailable():
            raise ScreenLocked(f"the screen is {screen_unavailable()} - Ivanti can't be operated")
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
            t_read = time.perf_counter()
            snap = snapshot(hwnd)
            read_ms = (time.perf_counter() - t_read) * 1000
            texts = [c.name for c in snap if c.ctype == "Text"]
            low = " ".join(texts).lower()
            page = page_of(snap, texts)
            if page != last_page:
                log(f"[New-UX] +{time.time() - t_start:.1f}s {page}  (read {read_ms:.0f} ms, {len(snap)} controls)")
                last_page = page

            # ---- old session still open on the server
            if "session already running" in low:
                want = "Connect" if ON_EXISTING_SESSION == "replace" else "Cancel"
                if press(s_find(snap, "Button", want)):
                    step.note("an old session was still open on the server - "
                              + ("replaced it" if want == "Connect" else "kept it (Cancel)"))
                    last_progress = time.time()
                    time.sleep(1)
                    continue

            # ---- "Select a Session": maximum sessions reached - a row must be selected first
            if "Select a Session" in texts:
                if ON_EXISTING_SESSION != "replace":
                    press(s_find(snap, "Button", "Cancel") or s_find(snap, "Text", "Cancel"))
                    raise StepFailed("maximum sessions reached - kept them (ON_EXISTING_SESSION = keep)")
                sess_tries += 1
                if sess_tries > 3:
                    raise StepFailed("couldn't end the old session on the 'Select a Session' page")
                try:
                    k = texts.index("Time")
                    rows = [t for t in texts[k + 1:] if t and t not in ("Connect", "Cancel")]
                except ValueError:
                    rows = []
                row = next((c for c in snap if c.ctype == "Text" and rows and c.name == rows[0]), None)
                if row and press(row):                     # select the session (the oldest, listed first)
                    time.sleep(0.5)
                    snap = snapshot(hwnd)
                    if press(s_find(snap, "Button", "Connect") or s_find(snap, "Text", "Connect")):
                        step.note(f"maximum sessions reached - ended the old session ({rows[0]})")
                        last_progress = time.time()
                        time.sleep(1.5)
                        continue
                time.sleep(UI_POLL)
                continue

            # ---- error page with Retry, e.g. "User input timeout. (1382)"
            retry = s_find(snap, "Button", "Retry")
            if retry and retry.enabled:
                err = next((t for t in texts if re.search(r"\(\d{3,5}\)", t)), "") or \
                    next((t for t in texts if "timed out" in t.lower() or "error" in t.lower()), "an error")
                if is_refusal(err):
                    press(s_find(snap, "Button", "Cancel"))
                    raise Refused(f"Ivanti: {err} - not retrying (protects your account)")
                error_retries += 1
                if error_retries > NX_ERROR_RETRIES:
                    raise StepFailed(f"Ivanti: {err} - still failing after {NX_ERROR_RETRIES} retries")
                if press(retry):
                    step.note(f"Ivanti said: {err} - pressed Retry ({error_retries}/{NX_ERROR_RETRIES})", YELLOW)
                    pressed_connect, tries, sent_at, box_missing_since = True, 0, 0.0, None
                    last_progress = time.time()
                    step.update("retrying")
                    time.sleep(0.5)
                    continue

            # ---- pre sign-in notice
            if "Pre Sign-In Notification" in texts:
                if press(s_find(snap, "Button", "Proceed")):
                    step.note("accepted pre sign-in notice (Proceed)")
                    step.update("waiting for token prompt")
                    last_progress = time.time()
                    time.sleep(0.3)
                else:
                    time.sleep(UI_POLL)                  # Proceed not ready yet - don't spin
                continue

            # ---- sign-in panel asking for username + password (no saved login)
            user_box = next((c for c in snap if c.ctype == "Edit" and c.name == "Username"), None)
            if "Sign In" in texts and user_box:
                if not creds_noted:
                    creds_noted = True
                    step.note(f"Ivanti asks for username + password for '{profile or 'this connection'}' "
                              "(nothing saved for it). Type them in the Ivanti window and tick "
                              "'Save settings' - I'll continue at the token step.", YELLOW)
                    step.note("Wrong connection? Press Esc, then run  vpn profile", GREY)
                    with contextlib.suppress(Exception):
                        ctypes.windll.user32.ShowWindow(hwnd, 9)          # SW_RESTORE
                        ctypes.windll.user32.SetForegroundWindow(hwnd)
                if GUARD:
                    GUARD.paused = True                  # let you type in Ivanti
                step.update("waiting for you to sign in to Ivanti")
                last_progress = last_window_seen = time.time()
                end = max(end, time.time() + 180)
                time.sleep(UI_POLL)
                continue
            if creds_noted and GUARD and GUARD.paused:
                GUARD.paused = False

            # ---- sign-in panel (token)
            if "Sign In" in texts:
                box = next((c for c in snap if c.ctype == "Edit"
                            and c.name.lower().startswith("please enter your secondary token")), None)
                if not box:
                    box_missing_since = box_missing_since or time.time()
                    waited = time.time() - box_missing_since
                    grace = 90 if creds_noted else MISSING_BOX_GRACE   # you just signed in: server is busy
                    step.update("server is checking your sign-in" if creds_noted
                                else f"token box missing · waiting {int(grace - waited) + 1}s")
                    if waited > grace:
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
            if name is None and not unfolded:
                unfolded = True                          # Advanced Details open? show the name again
                if nx_show_name(hwnd, snap):
                    continue
            if (name or "") != (profile or "").strip() and (profile or name is None):
                if time.time() - last_open > 2:          # don't hammer the menu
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
            elif status == "suspended":
                raise Suspended("suspended in Ivanti (by you) - not connecting; press Resume there")
            elif status in ("disconnected", "failed") and (
                    not pressed_connect or (time.time() - pressed_at > 15 and connect_presses < 3)):
                if press(s_find(snap, "Button", "Connect")):
                    if pressed_connect:
                        step.note(f"Ivanti still shows '{status}' - pressed Connect again")
                    pressed_connect, pressed_at = True, time.time()
                    connect_presses += 1
                    last_progress = time.time()
                    if connect_presses == 1:
                        step.note(f"pressed Connect{f' on {profile}' if profile else ''}")
                    step.update("waiting for sign-in notice")
        except (StepFailed, KeyboardInterrupt):
            raise
        except Exception as e:                          # UI changed mid-read - look again
            key = f"{type(e).__name__}: {e}"[:160]
            if key not in errors_logged:                # log each kind once per attempt
                errors_logged.add(key)
                log(f"[New-UX] +{time.time() - t_start:.1f}s read error (looking again): {key}")
        if time.time() - last_progress > STALL_SECONDS:
            if not (pressed_connect or busy_noted) and restarts:      # a restart didn't help either
                raise WindowDead(f"Ivanti's window doesn't react (it shows: {last_page or 'nothing'})")
            restart("Ivanti seems stuck" if pressed_connect or busy_noted else "Ivanti's window doesn't react")
            continue
        time.sleep(UI_POLL)
    raise StepFailed(f"not connected after {CONNECT_TIMEOUT}s (Ivanti shows: {last_page or 'nothing'})")


# ---------------------------------------------------------------- session ---
def parse_span(text):
    """'00d 07h 56m 40s', '7h 58m 21s', '1m 39s' -> seconds (None if it's something else)."""
    m = re.fullmatch(r"(?:(\d+)d)?\s*(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?", text.strip())
    if not m or not any(m.groups()):
        return None
    d, h, mi, sec = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + sec


def s_session(snap):
    """(seconds left, seconds used) from Ivanti's advanced details, or None."""
    texts = [c.name.strip().rstrip(":") for c in snap if c.ctype == "Text"]

    def after(label):
        for k, t in enumerate(texts):
            if t == label:
                return next((parse_span(x) for x in texts[k + 1:] if x and x != label), None)
        return None

    left, used = after("Session time remaining"), after("Session duration")
    return (left, used) if left and used is not None else None


class _Quiet:
    """Stands in for a Step where nothing should appear on screen."""
    arg = ""

    def note(self, text, color=None):
        log(text)

    def update(self, text):
        pass


def nx_panel_of(hwnd, profile, names, until):
    """Bring up `profile`'s details panel and return its snapshot, or None. The name is
    checked, so nothing is ever read from or pressed on another connection."""
    last_open = 0.0
    while time.time() < until:
        snap = snapshot(hwnd)
        if nx_details(snap)[0] == (profile or "").strip():
            return snap
        if time.time() - last_open > 2:
            last_open = time.time()
            if nx_show_name(hwnd, snap):
                continue
            nx_open_details(hwnd, profile, names, _Quiet())
        time.sleep(UI_POLL)
    return None


def nx_read_session(hwnd, profile, names, mouse=False, timeout=15):
    """Open Advanced Details, read the session times, fold it away again."""
    until = time.time() + timeout
    snap = nx_panel_of(hwnd, profile, names, until)
    if not snap:
        log(f"session time: couldn't open the details of {profile}")
        return None
    snap = nx_unfold(hwnd, "Advanced Details", lambda t: "Session time remaining" in t, mouse)
    if not snap:
        log("session time: 'Advanced Details' didn't open in any way")
        return None
    found = s_session(snap)
    while not found and time.time() < until:                 # open, values still loading
        time.sleep(0.4)
        snap = snapshot(hwnd)
        found = s_session(snap)
    if not found:
        log("session time: no usable values in Advanced Details")
    nx_show_name(hwnd, snap)
    return found


def read_session(profile, names):
    """(seconds left, seconds used) of the running session, or None. Never starts Ivanti.
    Raises Busy if it needs the mouse while you're using the laptop."""
    if os.name != "nt" or not profile or screen_unavailable():
        return None
    guard = None
    _READING.update(on=True, clicked=False)
    try:
        _iuia()
        if "click" in (best_way("Advanced Details"), best_way("Connection Details")) and idle_seconds() < READ_IDLE \
                and ctypes.windll.user32.FindWindowW("ApplicationFrameWindow", MAIN_TITLE):
            raise Busy                                   # before touching (or restoring) the window
        hwnd = find_newux_hwnd()
        if hwnd and _user_can_see(hwnd):
            guard = FocusGuard(_Quiet()) if FOCUS_GUARD else None
            return nx_read_session(hwnd, profile, names, mouse=True)
        found = classic_read_session(profile)
        if not found:
            guard = FocusGuard(_Quiet()) if FOCUS_GUARD else None
            found = classic_open_and_read(profile)
        return found
    except Busy:
        raise
    except Exception as e:
        log(f"couldn't read the session time: {type(e).__name__}: {e}")
        return None
    finally:
        _READING["on"] = False
        if guard:
            guard.stop()


def _user_can_see(hwnd) -> bool:
    return bool(ctypes.windll.user32.IsWindowVisible(hwnd))


# ---- Classic: File > Connections > Advanced Connection Details...
def classic_details_window(profile):
    return next((h for h, t in classic_windows() if t.strip() == f"Advanced details: {profile}"), None)


def classic_read_session(profile):
    hwnd = classic_details_window(profile)
    return s_session(snapshot(hwnd)) if hwnd else None


def find_menu_path(menu, wanted, count, text, sub):
    """Where the first item starting with `wanted` is, searching submenus too:
    ([(menu, position), ...] from the outside in, or None; every text seen)."""
    seen = []
    for k in range(count(menu)):
        t = text(menu, k).replace("&", "").split("\t")[0].strip()
        seen.append(t)
        if t.lower().startswith(wanted.lower()):
            return [(menu, k)], seen
        child = sub(menu, k)
        if child:
            path, more = find_menu_path(child, wanted, count, text, sub)
            seen += more
            if path:
                return [(menu, k)] + path, seen
    return None, seen


VK_RETURN, VK_ESCAPE, VK_RIGHT, VK_DOWN = 0x0D, 0x1B, 0x27, 0x28


def choose_menu_path(path, count, highlighted, is_open, key) -> bool:
    """Walk an open menu with keys and choose the last item of `path`. Enter is only sent
    while exactly that item is highlighted: its neighbours are Suspend and Delete."""
    def wait(cond, seconds=0.6):
        until = time.time() + seconds
        while time.time() < until:
            if cond():
                return True
            time.sleep(0.03)
        return cond()

    for depth, (menu, pos) in enumerate(path):
        if not wait(lambda: is_open(menu)):
            log(f"classic menu: level {depth + 1} didn't open")
            return False
        for _ in range(count(menu) + 2):
            if highlighted(menu, pos):
                break
            key(VK_DOWN)
            wait(lambda: highlighted(menu, pos), 0.15)
        if not highlighted(menu, pos):
            log(f"classic menu: couldn't highlight item {pos + 1} on level {depth + 1}")
            return False
        key(VK_RETURN if depth == len(path) - 1 else VK_RIGHT)
    return True


def classic_choose_from_file_menu(main, wanted) -> bool:
    """Open the File menu and choose an item, with messages sent to Ivanti only: no mouse,
    and nothing you type meanwhile is affected."""
    u32 = ctypes.windll.user32
    H, U = wintypes.HANDLE, wintypes.UINT
    u32.PostMessageW.argtypes = [wintypes.HWND, U, wintypes.WPARAM, wintypes.LPARAM]
    u32.SendMessageTimeoutW.argtypes = [wintypes.HWND, U, wintypes.WPARAM, wintypes.LPARAM, U, U,
                                        ctypes.POINTER(ctypes.c_size_t)]
    u32.FindWindowExW.argtypes, u32.FindWindowExW.restype = \
        [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR], wintypes.HWND
    u32.GetMenuItemCount.argtypes = [H]
    u32.GetMenuStringW.argtypes = [H, U, wintypes.LPWSTR, ctypes.c_int, U]
    u32.GetSubMenu.argtypes, u32.GetSubMenu.restype = [H, ctypes.c_int], H
    u32.GetMenuState.argtypes, u32.GetMenuState.restype = [H, U, U], U

    def popups():
        """{menu handle: its window} of Ivanti's open menus."""
        res, h = {}, None
        while True:
            h = u32.FindWindowExW(None, h, "#32768", None)
            if not h:
                return res
            if u32.IsWindowVisible(h) and _exe_of_hwnd(h) == "pulse.exe":
                menu = ctypes.c_size_t()
                u32.SendMessageTimeoutW(h, 0x1E1, 0, 0, 2, 500, ctypes.byref(menu))      # MN_GETHMENU
                res[menu.value] = h

    def text(menu, k):
        buf = ctypes.create_unicode_buffer(200)
        u32.GetMenuStringW(menu, k, buf, 200, 0x400)             # MF_BYPOSITION
        return buf.value

    def flags(menu, k):
        state = u32.GetMenuState(menu, k, 0x400)
        return 0 if state == 0xFFFFFFFF else state

    def key(vk):
        target = next(iter(popups().values()), None)
        if target:
            u32.PostMessageW(target, 0x100, vk, 1 | u32.MapVirtualKeyW(vk, 0) << 16)     # WM_KEYDOWN

    button = s_find(snapshot(main), "Button", "File")
    handle = button.wrap().handle if button else None
    if not handle:
        log("classic menu: no File button")
        return False
    l, t, r, b = button.rect
    at = ((b - t) // 2) << 16 | ((r - l) // 2)
    guard = GUARD
    if guard:
        guard.paused = True                                      # giving the keyboard back would close the menu
    try:
        u32.PostMessageW(handle, 0x201, 1, at)                   # WM_LBUTTONDOWN / UP
        u32.PostMessageW(handle, 0x202, 0, at)
        until, menus = time.time() + 1.5, {}
        while not menus and time.time() < until:
            time.sleep(0.05)
            menus = popups()
        root = next(iter(menus), None)
        if not root:
            log("classic menu: the File menu didn't open" if not menus else "classic menu: not a standard menu")
            return False
        path, seen = find_menu_path(root, wanted, u32.GetMenuItemCount, text, u32.GetSubMenu)
        if not path:
            log(f"classic menu: no '{wanted}' in {seen}")
            return False
        if flags(*path[-1]) & 3:                                 # MF_GRAYED | MF_DISABLED
            log(f"classic menu: '{wanted}' is greyed out (no connection selected?)")
            return False
        return choose_menu_path(path, u32.GetMenuItemCount, lambda m, k: bool(flags(m, k) & 0x80),   # MF_HILITE
                                lambda m: m in popups(), key)
    finally:
        time.sleep(0.15)
        for _ in range(4):                                       # close whatever is still open
            if not popups():
                break
            key(VK_ESCAPE)
            time.sleep(0.1)
        else:
            u32.PostMessageW(main, 0x1F, 0, 0)                   # WM_CANCELMODE
        if guard:
            guard.paused = False


def classic_open_and_read(profile):
    """Open the Advanced details window from the File menu, read it, close it."""
    main = next((h for h, t in classic_windows() if t == MAIN_TITLE), None)
    if not main:
        log("session time: Ivanti's window isn't open")
        return None
    if not classic_choose_from_file_menu(main, "Advanced Connection Details"):
        return None
    until, found, opened = time.time() + 6, None, None
    while not found and time.time() < until:
        time.sleep(0.2)
        opened = next((h for h, t in classic_windows() if t.startswith("Advanced details")), None)
        found = classic_read_session(profile)
    if opened:                                                   # also if it's another connection's
        press(s_find(snapshot(opened), "Button", "Close"))
    log("session time: read from the Classic window" if found else
        "session time: " + ("the window showed no usable values" if opened else "the window didn't open"))
    return found


def disconnect_ivanti(profile, names, timeout=20) -> bool:
    """Press Disconnect on `profile` and wait until the tunnel is down."""
    guard = FocusGuard(_Quiet()) if (FOCUS_GUARD and os.name == "nt") else None
    try:
        _iuia()
        until = time.time() + timeout
        hwnd = find_newux_hwnd()
        main = next((h for h, t in classic_windows() if t == MAIN_TITLE), None) if not hwnd else None
        if not hwnd and not main:
            start_pulse(_Quiet(), show=True)
        pressed, pressed_at = False, 0.0
        while time.time() < until:
            if not tunnel_adapter():
                return True
            if not pressed or time.time() - pressed_at > 6:      # ignored? once more
                pressed_at = time.time()
                hwnd = find_newux_hwnd()
                if hwnd:
                    snap = nx_panel_of(hwnd, profile, names, until)
                    pressed = bool(snap) and press(s_find(snap, "Button", "Disconnect"))
                else:
                    main = next((h for h, t in classic_windows() if t == MAIN_TITLE), None)
                    row = s_profile_row(snapshot(main), profile, names or [profile])[0] if main else None
                    pressed = bool(row) and press(row.get("disconnect"))
            time.sleep(0.5)
        return not tunnel_adapter()
    except Exception as e:
        log(f"couldn't disconnect: {type(e).__name__}: {e}")
        return not tunnel_adapter()
    finally:
        if guard:
            guard.stop()


class SessionTimer:
    """Knows when the server will end the running session (watch mode).

    Ivanti's 'Session time remaining' is always right. Its 'Session duration' is not: it starts
    again at zero after Suspend / Resume. So the end comes from the time remaining only, and the
    limit (needed to know the end of our next login without asking) is measured from our own login.
    """

    def __init__(self):
        self.names = [n for n, _ in ivanti_profiles()]
        saved = load_settings().get("profile")
        self.profile = saved if saved in self.names else self.names[0] if len(self.names) == 1 else None
        self.end = None                                  # when the server ends this session
        self.login = None                                # when it began, if we logged in ourselves
        self.limit = None                                # its full length, if that's certain
        self.approx = False                              # end remembered, not confirmed by Ivanti
        self.waiting = False                             # to be read when you're not using the mouse
        self.covered = 0                                 # tries in vain: another window is always on top
        self.warned, self.reads, self.next_read = False, 0, 0.0

    def connected(self, login=None):
        """A session is up. `login`: when it began, if we logged in ourselves."""
        self.end, self.login, self.approx, self.waiting, self.covered = None, login, False, False, 0
        self.warned, self.reads, self.next_read = False, 0, 0.0
        self.limit = (load_settings().get("server_limits") or {}).get(self.profile)
        if login and self.limit:                         # nothing to ask
            self._set_end(login + self.limit)
            return
        self.read()
        if not self.end:                                 # the end we remember, if it's still to come
            last = load_settings().get("session_end") or {}
            if last.get("profile") == self.profile and last.get("at", 0) > time.time() and not login:
                self.end, self.approx = last["at"], True

    def resumed(self):
        """Back after Suspend: the same session, and the server's clock kept running."""
        self.login = None                                # don't measure the limit across a pause
        if not self.end or self.end < time.time():
            self.connected()

    def _set_end(self, at):
        self.end, self.approx = at, False
        save_settings(session_end={"profile": self.profile, "at": at})

    def read(self):
        """Ask Ivanti. What it says always wins over what we remembered."""
        self.reads, self.next_read = self.reads + 1, time.time() + 600
        if DASH:
            DASH.act = {"verb": "Reading", "detail": "reading the session time", "t0": time.perf_counter(),
                        "row": "Watch"}
        try:
            self._learned(read_session(self.profile, self.names))
        except Busy as e:                                # quietly again later
            if str(e):
                log(f"session time: {e} - trying again later")
            self.reads, self.next_read, self.waiting = self.reads - 1, time.time() + e.wait, True
            self.covered += bool(str(e))
            if self.covered >= 3:                        # every try is visible for a moment: enough
                log("session time: giving up for this session")
                self.reads, self.waiting = 2, False
        else:
            self.waiting = False
        finally:
            if DASH:
                DASH.act = None
            if _READING["clicked"]:
                _READING["clicked"] = False
                say("read the session time in Ivanti (with the mouse, while you were idle)", GREY, GREY)

    def _learned(self, found):
        if not found:
            return
        left, _ = found
        self._set_end(time.time() + left)
        log(f"session time: {fmt_dur(left)} left")
        if self.login:                                   # ours from the start: now the limit is certain
            limit = round((self.end - self.login) / 60) * 60
            if limit != self.limit:
                log(f"session limit: {fmt_dur(limit)}")
                save_settings(server_limits={**(load_settings().get("server_limits") or {}), self.profile: limit})
            self.limit = limit

    def tick(self):
        """While connected, every check: fill in what's missing."""
        left = self.left()
        if left is not None and left < -120:             # outlived it: extended, or the limit changed
            self.end, self.limit, self.reads, self.next_read = None, None, 0, 0.0
        if (self.end is None or self.waiting) and self.profile:
            if self.reads < 2 and time.time() >= self.next_read and not screen_unavailable():
                self.read()
            elif os.name == "nt":
                with contextlib.suppress(Exception):     # Classic: you opened its details window
                    self._learned(classic_read_session(self.profile))

    def left(self):
        return self.end - time.time() if self.end else None

    def text(self):
        if not self.end:
            return ""
        return f" · session ends {'~' if self.approx else ''}{time.strftime('%H:%M', time.localtime(self.end))}"


def connect_ivanti(step: Step, profile=None, names=(), max_tries=None) -> str:
    guard = FocusGuard(step) if (FOCUS_GUARD and os.name == "nt") else None
    try:
        return _connect_ivanti(step, profile, names, max_tries)
    finally:
        if guard:
            guard.stop()


def _connect_ivanti(step: Step, profile=None, names=(), max_tries=None) -> str:
    max_tries = max_tries or MAX_TOKEN_TRIES
    try:
        secret = totp_secret()
    except Exception as e:
        raise StepFailed(f"can't read the TOTP secret: {e}")
    if not secret:
        if WATCHING:
            raise StepFailed("no TOTP secret saved (Credential Manager) - run  vpn setup")
        secret = ask_secret(step)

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
        if WATCHING and screen_unavailable():
            raise ScreenLocked(f"the screen is {screen_unavailable()} - Ivanti can't be operated")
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
                    raise (Refused if is_refusal(msg) else StepFailed)(f"Ivanti: {msg}")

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
        except Exception as e:   # a window closed/changed mid-action - just look again
            key = f"{type(e).__name__}: {e}"[:160]
            if key not in _CLASSIC_ERRS:
                _CLASSIC_ERRS.add(key)
                log(f"[Classic] read error (looking again): {key}")
        if time.time() - last_progress > STALL_SECONDS:
            if not (pressed_connect or ivanti_busy_noted) and restarts:
                raise WindowDead("Ivanti's window doesn't react")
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
        taskbar("ok")
        return True
    s = Step("Ivanti", "connect", "Tunneling")
    STATS["suspended"], STATS["session_start"] = False, None
    tokens_before = STATS["tokens_sent"]
    taskbar("busy")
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
        CLOCK.start()
        adapter = connect_ivanti(s, profile, names, max_tries)
    except Suspended as e:
        STATS["suspended"] = True
        s.warn(str(e))
        taskbar("wait")
        return False
    except StepFailed as e:
        STATS["locked_abort"], STATS["window_dead"] = isinstance(e, ScreenLocked), isinstance(e, WindowDead)
        STATS["refused"] = isinstance(e, Refused)
        s.fail(str(e))
        taskbar("error")
        return False
    if STATS["tokens_sent"] > tokens_before:         # a real login (not Ivanti resuming by itself)
        STATS["session_start"] = time.time()
    if MINIMIZE_IVANTI:
        minimize_ivanti()
    s.note("connected, letting Ivanti settle its routes")
    for left in range(VPN_SETTLE_SECONDS, 0, -1):
        s.update(f"settling {left}s")
        time.sleep(1)
    s.ok(f"Connected · {adapter}")
    taskbar("ok")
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


# ================================================================ update ===
def _http_get(url, timeout=8) -> bytes:
    """GET with the Windows/system proxy settings (urllib reads them itself)."""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": f"vpn-tool/{TOOL_VERSION}"})
    if PROXY:                                        # vpn config
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))
    else:
        opener = urllib.request.build_opener()
    with opener.open(req, timeout=timeout) as r:
        return r.read()


def remote_version(with_script=False, complete=False):
    """(version, vpn.py bytes or None) of the latest GitHub RELEASE - not the branch,
    so unfinished work pushed to main never reaches anyone. complete: only if its files are there.
    GitHub's "latest" is never a pre-release: those are only for test_versions = yes."""
    api = f"https://api.github.com/repos/{UPDATE_REPO}/releases"
    if TEST_VERSIONS:
        found = [r for r in json.loads(_http_get(api + "?per_page=20"))
                 if not r.get("draft") and re.fullmatch(r"v\d+(?:\.\d+)?", r["tag_name"])]
        if not found:
            raise ValueError("no release found")
        info = max(found, key=lambda r: ver_key(r["tag_name"][1:]))
    else:
        info = json.loads(_http_get(api + "/latest"))
    tag = info["tag_name"]
    ver = tag.lstrip("vV")
    if not re.fullmatch(r"\d+(?:\.\d+)?", ver):
        raise ValueError(f"unexpected release tag {tag}")
    if complete and not {"vpn.py", "vpn.exe"} <= {a.get("name") for a in info.get("assets", [])}:
        raise ValueError(f"v{ver} is still being built")
    if not with_script:
        return ver, None
    raw = _http_get(f"https://github.com/{UPDATE_REPO}/releases/download/{tag}/vpn.py", timeout=60)
    m = re.search(rb'^TOOL_VERSION\s*=\s*"(\d+(?:\.\d+)?)"', raw, re.M)
    if not m or m.group(1).decode() != ver:
        raise ValueError("the release's vpn.py doesn't match its version")
    return ver, raw


def changes_since(version, upto=None):
    """CHANGELOG.md entries newer than `version`, up to the release `upto`."""
    ref = f"v{upto}" if upto else UPDATE_BRANCH
    try:
        text = _http_get(f"https://raw.githubusercontent.com/{UPDATE_REPO}/{ref}/CHANGELOG.md").decode("utf-8", "replace")
    except Exception:
        return []
    lines, take = [], False
    for line in text.splitlines():
        m = re.match(r"^##\s+\[?v?(\d{8}(?:\.\d+)?)", line)
        if m:
            take = ver_key(m.group(1)) > ver_key(version) and \
                (not upto or ver_key(m.group(1)) <= ver_key(upto))
        elif take and line.strip().startswith(("-", "*")):
            lines.append(line.strip().lstrip("-* ").strip())
    return lines


def update_wanted(ver, settings) -> bool:
    """Suggest `ver`? Not if it's older, or the very version you rolled back from."""
    return bool(ver) and ver_key(ver) > ver_key(TOOL_VERSION) and ver != settings.get("skip_update")


def first_sentence(text) -> str:
    text = re.sub(r"\*\*|`", "", text)
    return re.split(r"(?<=[^.]{12})[.:] ", text, maxsplit=1)[0].rstrip(".")


class Updates:
    """Looks for a newer release in the background: at the start and every few hours while watching."""

    def __init__(self):
        self.ver, self.notes, self.next, self.busy = None, [], 0.0, False

    def tick(self):
        if UPDATE_CHECK_HOURS and UPDATE_REPO and not self.busy and time.time() >= self.next:
            self.next = time.time() + UPDATE_CHECK_HOURS * 3600
            self.busy = True
            threading.Thread(target=self.check, daemon=True).start()

    def check(self):
        try:
            ver, _ = remote_version(complete=True)
            save_settings(update_checked=time.time(), update_available=ver)
            if ver != self.ver and update_wanted(ver, load_settings()):
                notes = [first_sentence(x) for x in changes_since(TOOL_VERSION, ver)]
                self.notes = notes if len(notes) <= 7 else notes[:6] + [f"and {len(notes) - 6} more"]
                self.ver = ver                           # last: from now on it's shown
                log(f"update available: v{ver}")
        except Exception as e:                           # offline, or just being built: soon again
            log(f"no update check: {type(e).__name__}: {e}")
            self.next = min(self.next, time.time() + 1800)
        finally:
            self.busy = False


UPDATE = Updates()


def update_problem(e) -> str:
    if "404" in str(e):
        return "its files aren't ready yet (still building), try again in a few minutes"
    return f"{type(e).__name__}: {e}"


def make_room(path):
    """Free the name `path`. If that program is still running, it can only be renamed."""
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            move_file(path, f"{path}.{int(time.time() * 1000)}")


def install_update(ver, show):
    """Download release `ver` and put it in place of this program. The previous one is kept for
    vpn rollback. Raises if anything is wrong; then nothing has changed."""
    if FROZEN:
        show(f"downloading vpn.exe v{ver}")
        new = _http_get(f"https://github.com/{UPDATE_REPO}/releases/download/v{ver}/vpn.exe", timeout=180)
        if len(new) < 1_000_000 or new[:2] != b"MZ":            # sanity: a real Windows exe
            raise ValueError("the download doesn't look like vpn.exe")
        exe = sys.executable
        with open(exe + ".new", "wb") as f:
            f.write(new)
        make_room(exe + ".old")
        move_file(exe, exe + ".old")               # a running exe can be renamed, not overwritten
        try:
            move_file(exe + ".new", exe)
        except OSError:
            move_file(exe + ".old", exe)           # put it back: never leave nothing behind
            raise
    else:
        show(f"downloading vpn.py v{ver}")
        got, raw = remote_version(with_script=True)
        if got != ver:
            raise ValueError(f"v{got} came out meanwhile")
        compile(raw, "vpn.py", "exec")              # never install a broken download
        script = os.path.abspath(sys.argv[0])
        with open(script + ".new", "wb") as f:
            f.write(raw)
        with open(script, "rb") as cur, open(script + ".bak", "wb") as bak:
            bak.write(cur.read())
        move_file(script + ".new", script)
    save_settings(previous_version=TOOL_VERSION, skip_update=None)
    if running_installed():
        save_settings(installed_version=ver)


# ---- after u in watch mode: carry on in the new version, in the same window.
# The window belongs to the first process: when that one ends, Windows Terminal closes the tab. So it
# stays (doing nothing) and runs the new version inside; that one asks for a restart with RESTART_CODE.
# restart.json tells the new version what was going on. It deletes the file once it is up and running;
# if it ends with an error before that, the old version is put back.
RESTART_CODE = 75
RESTART_FILE = os.path.join(os.path.dirname(SETTINGS_FILE), "restart.json")
CHILD_ENV = "VPNTOOL_CHILD"
CHILD = bool(os.environ.pop(CHILD_ENV, None))            # popped: Ivanti and others don't inherit it


def own_command(*args):
    return ([sys.executable] if FROZEN else
            [sys.executable.replace("pythonw.exe", "python.exe"), os.path.abspath(sys.argv[0])]) + list(args)


def read_restart():
    try:
        with open(RESTART_FILE, encoding="utf-8") as f:
            return dict(json.load(f))
    except (OSError, ValueError):
        return {}


def write_restart(info):
    with open(RESTART_FILE, "w", encoding="utf-8") as f:
        json.dump(info, f)


def new_version_runs():
    """The new version got this far: no way back needed. Its first act is to learn what was going on."""
    if CHILD:
        RESUME.update(read_restart())
        with contextlib.suppress(OSError):
            os.remove(RESTART_FILE)


def continue_in_new_version(info):
    with contextlib.suppress(OSError):               # without it: a normal start, just less to tell
        write_restart(info)
    stop_dash()
    ONE.release()
    if CHILD:
        os._exit(RESTART_CODE)
    code = run_new_version()
    out(CURSOR_SHOW if VT else "", end="")
    taskbar("off")
    os._exit(code if 0 <= code < 256 else 1)


def run_new_version() -> int:
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)         # Ctrl+C is for the one inside
    while True:
        code = subprocess.call(own_command("watch"), env={**clean_env(), CHILD_ENV: "1"})
        if code == RESTART_CODE:
            continue                                     # updated again
        info = read_restart()
        if code == 0 or not info or info.get("failed"):
            with contextlib.suppress(OSError):
                os.remove(RESTART_FILE)
            return code
        log(f"v{info.get('to')} didn't start (code {code}) - going back to v{info.get('from')}")
        me = own_command()[-1]
        try:
            swap_files(me, me + (".old" if FROZEN else ".bak"))
        except OSError as e:
            log(f"couldn't go back: {e}")
            return code
        save_settings(skip_update=info.get("to"), previous_version=info.get("to"),
                      **({"installed_version": info.get("from")} if running_installed() else {}))
        write_restart({**info, "failed": info.get("to")})


def launcher_outdated() -> bool:
    """Is Win+R's small vpn.exe (not this program) older than this version wants?"""
    return (running_installed() and os.path.exists(os.path.join(tool_home(), "launch.txt"))
            and os.path.exists(os.path.join(winr_dir(), "vpn.exe"))
            and (load_settings().get("launcher_version") != LAUNCHER_VERSION
                 or not os.path.exists(os.path.join(tool_home(), PLAIN_OK))))


def update_launcher() -> bool:
    """Bring it up to date: from inside vpn-core.exe, or from this version's release on GitHub."""
    mine = bundled("vpnlauncher.exe")
    if mine:
        with open(mine, "rb") as f:
            new = f.read()
    else:
        new = _http_get(f"https://github.com/{UPDATE_REPO}/releases/download/v{TOOL_VERSION}/vpnlauncher.exe",
                        timeout=60)
    if new[:2] != b"MZ" or not 5_000 < len(new) < 1_000_000:
        raise ValueError("the download doesn't look like the launcher")
    for name in ("vpn.exe", "vpnoff.exe"):
        dest = os.path.join(winr_dir(), name)
        with open(dest + ".new", "wb") as f:
            f.write(new)
        try:
            move_file(dest + ".new", dest, 1)
        except PermissionError:                          # running right now: it can be renamed
            with contextlib.suppress(OSError):
                os.remove(dest + ".old")
            move_file(dest, dest + ".old")
            move_file(dest + ".new", dest)
    allow_plain_start()
    save_settings(launcher_version=LAUNCHER_VERSION)
    log(f"Win+R launcher updated (version {LAUNCHER_VERSION})")
    return True


PLAIN_OK = "no-admin-ok.txt"                             # the same name as in vpnlauncher.c


def allow_plain_start(ok=True):
    """Tell the launcher whether the installed program can start without administrator rights."""
    path = os.path.join(tool_home(), PLAIN_OK)
    if ok:
        with open(path, "w", encoding="ascii") as f:
            f.write("Tells the Win+R launcher that this version can start without administrator rights.\n")
    else:
        with contextlib.suppress(OSError):
            os.remove(path)


def background_launcher_update():
    """After an update: the launcher too. If it fails (offline ...), the next start tries again."""
    if not launcher_outdated():
        return

    def work():
        try:
            update_launcher()
        except Exception as e:
            log(f"Win+R launcher not updated yet: {type(e).__name__}: {e}")
    threading.Thread(target=work, daemon=True).start()


def finish_launcher(s):
    """vpn update, when this version is the latest: the launcher may still be missing."""
    if not launcher_outdated():
        return
    s.update("updating the Win+R launcher")
    try:
        update_launcher()
        s.note("Win+R launcher updated")
    except Exception as e:
        s.note(f"couldn't update the Win+R launcher ({type(e).__name__}) - trying again at the next start", YELLOW)


def mode_update():
    s = Step("Update", UPDATE_REPO, "Checking")
    try:
        s.update("checking the latest release")
        ver, _ = remote_version()
    except Exception as e:
        s.fail(f"can't reach GitHub ({type(e).__name__}) - behind a proxy or offline?")
        out()
        return
    save_settings(update_checked=time.time(), update_available=ver)
    if ver_key(ver) <= ver_key(TOOL_VERSION):
        finish_launcher(s)
        s.ok(f"you have the latest version (v{TOOL_VERSION})")
        out()
        return
    try:
        install_update(ver, s.update)
    except Exception as e:
        (s.warn if "404" in str(e) else s.fail)(f"not updated to v{ver}: {update_problem(e)}")
        out()
        return
    for line in changes_since(TOOL_VERSION, ver)[:12]:
        s.note(line)
    s.note("problems with it?  vpn rollback  brings this one back")
    s.ok(f"updated v{TOOL_VERSION} → v{ver}")
    out()
    # old-style install (the big exe sits in WindowsApps): let the new version switch
    # Win+R to the small launcher, so it opens straight in Windows Terminal
    if FROZEN and os.path.dirname(os.path.abspath(sys.executable)).lower() == winr_dir().lower() and \
            not os.path.exists(os.path.join(tool_home(), "launch.txt")):
        say("Switching Win+R to the new fast launcher…", GREY, ACCENT)
        with contextlib.suppress(Exception):
            subprocess.run([sys.executable, "install"], env=clean_env())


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
    if DASH:
        DASH.act = {"verb": "Starting", "detail": "checking Python packages", "t0": time.perf_counter(), "row": "Start"}
    missing = [m for m in modules if importlib.util.find_spec(m) is None]
    log(f"python packages: {'missing ' + ', '.join(missing) if missing else 'ok'}")
    if DASH:
        DASH.act = None
    if not missing:
        return True
    names = [PACKAGES[m] for m in missing]
    s = Step("Setup", "first run", "Installing")
    s.note("missing: " + ", ".join(names))
    s.update("pip install " + " ".join(names))
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "-q", *pip_args(), *names],
                       capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    importlib.invalidate_caches()
    still = [m for m in missing if importlib.util.find_spec(m) is None]
    if r.returncode != 0 or still:
        err = (r.stderr or r.stdout).strip().splitlines()
        s.note(err[-1] if err else "pip failed", RED)
        s.fail("couldn't install - behind a proxy? set it with  vpn config")
        return False
    s.ok("installed " + ", ".join(names))
    return True


def relaunch_as_admin():
    """Re-run elevated - inside Windows Terminal if it's installed, so glyphs render."""
    try:
        if FROZEN:
            cmd = [sys.executable] + sys.argv[1:]
        else:
            cmd = [sys.executable.replace("pythonw.exe", "python.exe"),
                   os.path.abspath(sys.argv[0])] + sys.argv[1:]
        cwd = os.path.dirname(cmd[0] if FROZEN else cmd[1])
        shell = ctypes.windll.shell32.ShellExecuteW
        reset_frozen_env()                 # ShellExecute passes our environment on
        wt = shutil.which("wt.exe")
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
    if not routes_only:                              # that one never touches Ivanti
        only_one()
    t0 = time.perf_counter()
    start_dash(MODES["routes" if routes_only else "watch" if watch else "connect"])
    UPDATE.tick()
    log(f"===== vpn {'routes' if routes_only else 'watch' if watch else 'connect'} started =====")
    for problem in CONFIG_PROBLEMS:
        say(f"config.txt {problem} - fix it with  vpn config", WHITE, YELLOW)
    if not routes_only and not ensure_packages(["pywinauto", "pyotp", "keyring"]):
        finish(False, t0, "Missing Python packages.")
    new_version_runs()
    if not routes_only:
        ensure_secret()
    pre = None
    log("checking network adapters")
    if DASH:
        DASH.act = {"verb": "Starting", "detail": "checking network adapters", "t0": time.perf_counter(), "row": "Start"}
    try:
        up = tunnel_adapter(strict=True)
        log(f"network adapters: ok (tunnel {'up' if up else 'down'})")
    except AdaptersStuck as e:
        finish(False, t0, str(e) + ".")
    if DASH:
        DASH.act = None
    if not routes_only and ROUTES_BEFORE_CONNECT and not tunnel_adapter():
        pre = step_routes(why="adding routes before connecting, so internet keeps working when the tunnel comes up")
    earlier = [] if routes_only else recent_token_fails()
    if earlier and not tunnel_adapter():
        say(f"{len(earlier)} login{'s' if len(earlier) > 1 else ''} with a code failed in the last hour - "
            "sending one code at most now, so your account doesn't get locked", WHITE, YELLOW)
    if not routes_only and not step_vpn(max_tries=WATCH_TOKEN_TRIES if earlier else None):
        if (STATS["tokens_sent"] or STATS.get("refused")) and not STATS.get("suspended"):
            note_token_fails(STATS["tokens_sent"] or 1)
        if STATS.get("suspended"):
            nif = step_routes(prefer=pre)
            finish(True, t0, "VPN is suspended (you paused it in Ivanti) - press Resume there.",
                   watch_nif=nif, watch=watch)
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
    if not ONE.acquire():
        say("another VPN Tool window is watching and will add the routes again - stop it there first (Esc)",
            WHITE, YELLOW)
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


def dump_ivanti_windows():
    """Every Ivanti-looking window as [(header, [control lines])], whichever program owns it
    (Classic = Pulse.exe, New-UX = ApplicationFrameHost.exe). Edit boxes only say filled/empty."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from pywinauto import Desktop
    res = []
    for w in Desktop(backend="uia").windows():
        try:
            title = w.window_text() or ""
            pid = w.element_info.process_id
            exe = _proc_name(pid)
        except Exception:
            continue
        if not looks_like_ivanti(title, exe):
            continue
        info = w.element_info
        head = (f"{title or '(no title)'}  process={exe} pid={pid} class={info.class_name} "
                f"framework={getattr(info, 'framework_id', '?')}")
        try:
            kids = w.descendants()
        except Exception as e:
            res.append((head, [f"could not read controls: {e}"]))
            continue
        lines = []
        for c in kids:
            i = c.element_info
            extra = ""
            if i.control_type == "Edit":
                with contextlib.suppress(Exception):
                    extra += "  <filled>" if c.get_value() else "  <empty>"
            with contextlib.suppress(Exception):
                if not c.is_enabled():
                    extra += "  [disabled]"
            with contextlib.suppress(Exception):
                r = c.rectangle()
                extra += f"  @{r.left},{r.top},{r.right},{r.bottom}"
            lines.append(f"{i.control_type:<10} {i.name!r:<42} id={i.automation_id} class={i.class_name}{extra}")
        res.append((head, lines or ["(no controls exposed)"]))
    return res


def mode_inspect():
    """Show the controls of every open Ivanti window."""
    if not ensure_packages(["pywinauto"]):
        return
    subprocess.Popen([pulse_exe(), "-show"])
    say("Open each Ivanti window, press Enter to dump it, q + Enter to quit.", GREY, ACCENT)
    while input(f"\n{fg(ACCENT)}>{RESET} ").strip().lower() != "q":
        try:
            wins = dump_ivanti_windows()
        except Exception as e:
            out(f"  {fg(RED)}could not list windows: {e}{RESET}")
            continue
        for head, lines in wins:
            out(f"\n{fg(GREEN)}●{RESET} {BOLD}{head}{RESET}")
            for k, line in enumerate(lines):
                out((f"  {fg(GREY)}{G['elbow']}{RESET}  " if k == 0 else "     ") + line)
        if not wins:
            out(f"  {fg(YELLOW)}no Ivanti windows found - is one open on screen?{RESET}")


# ---------------------------------------------------------------- report ---
REPORT_LOG_LINES = 4000


class Redactor:
    """Replaces private details with stable placeholders (the same name always gets the
    same number), so a report stays readable but can be passed on."""

    def __init__(self, connections=(), hosts=(), user="", machine="", domain="", home=""):
        self.words = []                                  # [(regex, replacement)]
        self.ips = {}
        for k, h in enumerate(sorted({h for h in hosts if h}, key=len, reverse=True), 1):
            self._add(h, f"<server-{k}>")
        if home:
            self._add(home, "<home>")
        for n, name in enumerate(dict.fromkeys(c.strip() for c in connections if c and c.strip()), 1):
            self._add(name, f"<connection-{n}>", ignore_case=False)
        for val, label in ((machine, "<pc>"), (user, "<user>"), (domain, "<domain>")):
            if val and len(val) > 2:
                self._add(val, label)

    def _add(self, text, label, ignore_case=True):
        self.words.append((len(text), re.compile(r"(?<![A-Za-z0-9])" + re.escape(text) + r"(?![A-Za-z0-9])",
                                                 re.I if ignore_case else 0), label))
        self.words.sort(key=lambda w: -w[0])             # longest first: 'TE-2' before 'TE'

    def _ip(self, m):
        ip = m.group(0)
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return ip
        if ip in [h for h, _ in CHECK_TARGETS] or a in ipaddress.ip_network("192.168.0.0/16") or \
                a.is_loopback or a.is_unspecified:
            return ip                                    # home-router style addresses say nothing
        kind = "internal" if a.is_private else "public"
        return self.ips.setdefault(ip, f"<{kind}-ip-{len(self.ips) + 1}>")

    def __call__(self, text):
        text = ANSI_RE.sub("", text)
        text = re.sub(r"(sent token )[\d ]+\d", r"\1<code>", text)
        text = re.sub(r"(?i)(secret=)[A-Z2-7]+", r"\1<secret>", text)
        text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "<email>", text)
        for _, rx, label in self.words:
            text = rx.sub(label, text)
        text = re.sub(r"(?i)(https?://)(?!github\.com|<)[^\s/'\"]+", r"\1<server>", text)
        return re.sub(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])", self._ip, text)


def file_version(path):
    """File version of a Windows program ('22.8.6.44527'), or '?'."""
    try:
        ver = ctypes.windll.version
        n = ver.GetFileVersionInfoSizeW(path, None)
        buf = ctypes.create_string_buffer(n)
        if not n or not ver.GetFileVersionInfoW(path, 0, n, buf):
            return "?"
        val, size = ctypes.c_void_p(), wintypes.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(val), ctypes.byref(size)):
            return "?"
        d = ctypes.cast(val, ctypes.POINTER(wintypes.DWORD * 4)).contents
        return f"{d[2] >> 16}.{d[2] & 0xFFFF}.{d[3] >> 16}.{d[3] & 0xFFFF}"
    except Exception:
        return "?"


def config_summary() -> str:
    """config.txt for a bug report: no company networks, no proxy address."""
    values, problems = read_config()
    said = [f"{name} = " + (f"({len(values[const])} networks)" if const == "KEEP_ON_VPN" else
                            "(set)" if const == "PROXY" else as_text(values[const]))
            for name, const, *_ in OPTIONS if const in values]
    return "; ".join(said + problems) or "all default"


def report_summary(windows):
    """[(label, value)] - what a bug report always needs."""
    def safe(fn):
        try:
            return fn()
        except Exception as e:
            return f"? ({type(e).__name__}: {e})"

    def windows_version():
        v = sys.getwindowsversion()
        return f"{'11' if v.build >= 22000 else v.major} (build {v.build})"

    def routes():
        nif = internet_interfaces()[0]
        want, dele, add = plan(nif, forward_table())
        return f"{len(want) - len(add)} of {len(want)} in place, {len(dele)} to remove"

    keep = {k: v for k, v in load_settings().items() if k != "profile"}
    return [
        ("tool", f"v{TOOL_VERSION} · " + ("vpn.exe" if FROZEN else f"vpn.py on Python {sys.version.split()[0]}")
         + (" · installed copy" if safe(running_installed) is True else " · not the installed copy")),
        ("windows", safe(windows_version)),
        ("terminal", "Windows Terminal" if os.environ.get("WT_SESSION") else "classic console"),
        ("ivanti", safe(lambda: file_version(pulse_exe()))),
        ("ivanti ui", "New-UX" if any("ApplicationFrame" in h for h, _ in windows) else
         "Classic" if windows else "no window open"),
        ("connections", str(len(ivanti_profiles()))),
        ("vpn tunnel", safe(lambda: tunnel_adapter(strict=True) or "down")),
        ("routes", safe(routes)),
        ("adapters", safe(lambda: "; ".join(sorted({r.descr for r in adapters()
                                                    if r.dwOperStatus == IF_OPER_OPERATIONAL})))),
        ("settings", json.dumps(keep, sort_keys=True)),
        ("config", safe(config_summary)),
    ]


def read_log_tail(lines=REPORT_LOG_LINES):
    rows = []
    for path in (LOG_FILE + ".1", LOG_FILE):
        with contextlib.suppress(OSError):
            with open(path, encoding="utf-8", errors="replace") as f:
                rows += f.read().splitlines()
    return rows[-lines:]


def build_report(windows, summary, log_lines, redact):
    """{file name: text} of the report, everything passed through `redact`."""
    dump = "\n\n".join("\n".join([f"● {head}"] + [f"     {x}" for x in lines]) for head, lines in windows)
    files = {
        "summary.txt": "\n".join(f"{k:<12} {v}" for k, v in summary),
        "vpn.log": "\n".join(log_lines),
        "ivanti-windows.txt": dump or "no Ivanti window was open",
    }
    return {name: redact(text) + "\n" for name, text in files.items()}


def mode_report():
    """One zip for bug reports: summary + log + open Ivanti windows, private details removed."""
    import zipfile
    if not ensure_packages(["pywinauto"]):
        return
    s = Step("Report", "", "Collecting")
    windows = []
    try:
        s.update("reading the open Ivanti windows")
        windows = dump_ivanti_windows()
        if not windows:
            subprocess.Popen([pulse_exe(), "-show"])
            time.sleep(3)
            windows = dump_ivanti_windows()
    except Exception as e:
        s.note(f"couldn't read Ivanti's windows: {e}", YELLOW)
    s.update("collecting versions, routes and the log")
    summary, log_lines = report_summary(windows), read_log_tail()
    profs = ivanti_profiles()
    names = [n for n, _ in profs] + [load_settings().get("profile") or ""]
    for text in [h for h, _ in windows] + [x for _, ls in windows for x in ls]:
        names += re.findall(r"'Connection Name ([^']+?)(?:\\n)?'", text) + \
            re.findall(r"(?:Connect to|Advanced details): ([^'\s]+)", text)
    redact = Redactor(names, [h for _, h in profs], user=getpass.getuser(),
                      machine=os.environ.get("COMPUTERNAME", ""), domain=os.environ.get("USERDOMAIN", ""),
                      home=os.path.expanduser("~"))
    files = build_report(windows, summary, log_lines, redact)
    folder = os.path.join(os.path.expanduser("~"), "Downloads")
    if not os.path.isdir(folder):
        folder = os.path.expanduser("~")
    path = os.path.join(folder, f"vpn-report-{time.strftime('%Y%m%d-%H%M%S')}.zip")
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in files.items():
                z.writestr(name, text)
    except OSError as e:
        s.fail(f"couldn't write the report: {e}")
        return
    s.note(f"summary · {len(log_lines)} log lines · {len(windows)} Ivanti window(s)")
    s.note("removed: names, servers, addresses, codes - still, have a look before you share it")
    s.ok(path)
    out()
    with contextlib.suppress(Exception):
        subprocess.Popen(f'explorer /select,"{path}"')


# -------------------------------------------------------------- rollback ---
def script_version(path):
    """TOOL_VERSION inside a vpn.py file, or None if it isn't a usable copy of the tool."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
        m = re.search(rb'^TOOL_VERSION\s*=\s*"(\d+(?:\.\d+)?)"', raw, re.M)
        compile(raw, "vpn.py", "exec")
        return m.group(1).decode() if m else None
    except (OSError, SyntaxError, ValueError):
        return None


def swap_files(a, b):
    """Exchange two files. Works on a running exe (renaming is allowed, overwriting isn't)."""
    tmp = a + ".swap"
    with contextlib.suppress(OSError):
        os.remove(tmp)
    move_file(a, tmp)
    try:
        move_file(b, a)
    except OSError:
        move_file(tmp, a)                       # put it back: never leave nothing behind
        raise
    move_file(tmp, b)


def mode_rollback():
    """Go back to the version before the last update (the two copies are swapped)."""
    s = Step("Rollback", "", "Restoring")
    if FROZEN:
        cur, old = sys.executable, sys.executable + ".old"
        ver = load_settings().get("previous_version")
    else:
        cur = os.path.abspath(sys.argv[0])
        old = cur + ".bak"
        ver = script_version(old) if os.path.exists(old) else None
    if not os.path.exists(old):
        s.fail("no previous version saved - it is kept from the next  vpn update  on")
    elif not FROZEN and not ver:
        s.fail(f"the saved copy is damaged - nothing changed ({old})")
    elif ver == TOOL_VERSION:
        s.warn(f"the saved copy is also v{ver} - nothing to go back to")
    else:
        try:
            swap_files(cur, old)
        except OSError as e:
            s.fail(f"couldn't swap the files: {e} - nothing changed")
        else:
            if FROZEN and running_installed() and ver_key(ver) < ver_key("20261231.3"):
                allow_plain_start(False)             # that one can only run as administrator
            save_settings(previous_version=TOOL_VERSION, skip_update=TOOL_VERSION,
                          **({"installed_version": ver} if ver and running_installed() else {}))
            s.note(f"v{TOOL_VERSION} is kept too, and won't be suggested again until a newer one is out")
            s.note("to go forward again:  vpn update")
            s.ok(f"v{TOOL_VERSION} → {'v' + ver if ver else 'the previous version'} · start  vpn  again to use it")
    out()


class ConfigScreen:
    """vpn config: the list of settings. Every change is saved at once."""

    def __init__(self):
        self.at, self.typed, self.error, self.note = 0, None, "", ""
        self.changed, self.height = False, 0

    def option(self):
        name, const, parse, example, about = OPTIONS[self.at]
        return name, const, parse, example, about

    def lines(self):
        values, problems = read_config()
        rows = [f"  {fg(GREY)}settings{RESET}"]
        for k, (name, const, _, _, _) in enumerate(OPTIONS):
            here, yours = k == self.at, const in values
            val = as_text(values.get(const, DEFAULTS[const])) or "none"
            label = name.replace("_", " ")
            br = "└" if k == len(OPTIONS) - 1 else "├"
            mark = f"{fg(ACCENT)}{G['arrow']} {BOLD}" if here else "  "
            shown = f"{val}{RESET}" if yours else f"{fg(GREY)}{val}{RESET}"
            if here and self.typed is not None:
                shown = f"{fg(ACCENT)}{self.typed[-max(10, cols() - 34):]}▏{RESET}"
            rows.append(f"  {fg(GREY)}{br}{RESET} {mark}{label:<22}{RESET} {shown}"
                        + (f"  {fg(ACCENT)}● changed{RESET}" if yours and self.typed is None else ""))
        _, _, parse, example, about = self.option()
        rows += [""] + [f"  {x}" for part in about.split("\n") for x in textwrap.wrap(part, max(30, cols() - 4))]
        if example:
            rows.append(f"  {fg(GREY)}example: {example}{RESET}")
        rows += [""] + [f"  {fg(YELLOW)}● config.txt {p}{RESET}" for p in problems]
        if self.error:
            rows.append(f"  {fg(RED)}● {self.error}{RESET}")
        elif self.note:
            rows.append(f"  {fg(GREEN)}●{RESET} {self.note}")
        if self.typed is not None:
            keys = "enter to save · esc to cancel · empty = default"
        else:
            keys = "↑/↓ choose · enter to change · d for default · esc to close"
        return rows + ["", f"  {fg(GREY)}{keys}{RESET}"]

    def draw(self):
        rows = [cut_ansi(x, cols() - 1) + CLR for x in self.lines()]
        up = f"\x1b[{self.height - 1}A" if self.height > 1 else ""
        with contextlib.suppress(OSError):
            if os.get_terminal_size().lines < len(rows) + 7:       # small window: no room for the logo
                up = "\x1b[2J\x1b[H"
        out(f"{up}\r" + "\n".join(rows) + "\x1b[J", end="")
        self.height = len(rows)

    def save(self, value):
        name, const, *_ = self.option()
        try:
            save_option(name, value)
        except OSError as e:
            self.error = f"couldn't save it: {e}"
            return
        now = as_text(read_config()[0].get(const, DEFAULTS[const])) or "none"
        self.note = f"saved: {name.replace('_', ' ')} = {now}" + ("" if value else " (default)")
        self.typed, self.changed = None, True

    def key(self, k) -> bool:
        """Handle one key; False = close."""
        name, const, parse, *_ = self.option()
        self.error = ""
        if self.typed is not None:                       # typing a value
            if k == "esc":
                self.typed = None
            elif k == "enter":
                why = []
                got = parse(self.typed.strip(), why.append) if self.typed.strip() else None
                if why:
                    self.error = why[0].replace(" - skipped", "")
                else:
                    self.save("" if got is None else as_text(got))
            elif k in ("\x08", "\x7f"):
                self.typed = self.typed[:-1]
            elif len(k) == 1 and k.isprintable():
                self.typed += k
            return True
        self.note = ""
        if k == "esc":
            return False
        if k in ("up", "down"):
            self.at = (self.at + (1 if k == "down" else -1)) % len(OPTIONS)
        elif k in ("d", "D"):
            self.save("")
        elif k == "enter":
            value = as_text(read_config()[0].get(const, DEFAULTS[const]))
            choices = getattr(parse, "choices", None)
            if choices:                                  # yes / no and the like: just the next one
                self.save(choices[(choices.index(value) + 1) % len(choices)])
            else:
                self.typed = value
        return True


def mode_config():
    """Show the settings and change them with the keyboard."""
    if not (msvcrt and VT):                              # no live screen here: just show them
        values, problems = read_config()
        for name, const, *_ in OPTIONS:
            say(f"{name} = {as_text(values.get(const, DEFAULTS[const])) or 'none'}")
        for p in problems:
            say(p, YELLOW)
        say(f"change them in {CONFIG_FILE}", GREY)
        return
    screen = ConfigScreen()
    out(CURSOR_HIDE, end="")
    screen.draw()
    while screen.key(read_key()):
        screen.draw()
    out("\n")
    if screen.changed:
        say("Saved. Already watching? Start  vpn  again and press y to use it now.",
            WHITE, GREEN)
        out()
        if own_window():
            time.sleep(3)


def mode_profile():
    s = Step("Profile", "choose", "Choosing")
    profile, names = pick_profile(s, force=True)
    if not names and not is_admin():
        s.skip("Ivanti's connection list needs administrator rights")
        need_admin()
    elif not names:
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


def tool_home():
    return os.path.join(os.environ.get("LOCALAPPDATA", ""), "VPNTool")


def bundled(name):
    """A file packed inside vpn.exe (the launcher, vpn.py)."""
    p = os.path.join(getattr(sys, "_MEIPASS", ""), name)
    return p if FROZEN and os.path.isfile(p) else None


def clean_env():
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("_PYI") or k in ("_MEIPASS2", "_MEIPASS", "PYTHONHOME", "PYTHONPATH"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def find_python():
    """A real Python 3.8+ on this PC (not the Microsoft Store placeholder), or None."""
    tries = []
    if shutil.which("py"):
        tries.append([shutil.which("py"), "-3"])
    for name in ("python.exe", "python3.exe"):
        w = shutil.which(name)
        if w and "windowsapps" not in w.lower():
            tries.append([w])
    for pat in (r"%LOCALAPPDATA%\Programs\Python\Python3*\python.exe",
                r"%ProgramFiles%\Python3*\python.exe"):
        tries += [[x] for x in sorted(glob.glob(os.path.expandvars(pat)), reverse=True)]
    for t in tries:
        try:
            r = subprocess.run(t + ["-c", "import sys; assert sys.version_info >= (3, 8); print(sys.executable)"],
                               capture_output=True, text=True, timeout=20, env=clean_env(),
                               creationflags=CREATE_NO_WINDOW)
            exe = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
            if exe and os.path.isfile(exe) and "windowsapps" not in exe.lower():
                return exe.replace("pythonw.exe", "python.exe")
        except Exception:
            continue
    return None


def _replace_file(src, dest):
    """Copy src over dest even if dest is running (rename it to .old first)."""
    if os.path.exists(dest):
        old = dest + ".old"
        with contextlib.suppress(OSError):
            os.remove(old)
        with contextlib.suppress(OSError):
            move_file(dest, old)
    shutil.copy2(src, dest)


def install_fast(s, target):
    """vpn.exe install: Win+R gets the tiny launcher (opens Windows Terminal directly, no
    black window). It runs vpn.py with your Python when you have one (fast start),
    otherwise a copy of this exe. Returns True when done."""
    launcher, script = bundled("vpnlauncher.exe"), bundled("vpn.py")
    if not launcher:
        return False                                 # old-style build: caller copies the exe
    home = tool_home()
    os.makedirs(home, exist_ok=True)
    prog, arg, kind = None, "", "exe"
    py = find_python() if script else None
    if py:
        s.note(f"Python found: {py}")
        s.update("installing pywinauto, pyotp, keyring for it (one time)")
        r = subprocess.run([py, "-m", "pip", "install", "--disable-pip-version-check", "-q",
                            *pip_args(), "pywinauto", "pyotp", "keyring"],
                           capture_output=True, text=True, env=clean_env(), creationflags=CREATE_NO_WINDOW)
        if r.returncode == 0:
            s.update("preparing UI automation (one time)")
            subprocess.run([py, "-c", "from pywinauto.uia_defines import IUIA; IUIA()"],
                           capture_output=True, env=clean_env(), timeout=180, creationflags=CREATE_NO_WINDOW)
            dest = os.path.join(home, "vpn.py")
            if os.path.exists(dest):
                with contextlib.suppress(OSError):
                    shutil.copy2(dest, dest + ".bak")
            shutil.copy2(script, dest)
            prog, arg, kind = py, dest, "python"
            s.note(f"vpn.py  →  {dest}  (runs with your Python: fast start)")
        else:
            err = (r.stderr or r.stdout).strip().splitlines()
            s.note("pip failed (" + (err[-1] if err else "?") + ") - using the exe instead", YELLOW)
    if not prog:
        dest = os.path.join(home, "vpn-core.exe")
        if os.path.abspath(sys.executable).lower() != dest.lower():
            _replace_file(sys.executable, dest)
        prog = dest
        s.note(f"vpn.exe  →  {dest}")
    with open(os.path.join(home, "launch.txt"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(prog + "\n" + arg + "\n")
    for name in ("vpn.exe", "vpnoff.exe"):
        _replace_file(launcher, os.path.join(target, name))
    for name in ("vpn.cmd", "vpnoff.cmd"):                 # old launchers would get in the way
        with contextlib.suppress(OSError):
            os.remove(os.path.join(target, name))
    s.note("vpn.exe, vpnoff.exe  →  Win+R launcher (opens Windows Terminal directly)")
    allow_plain_start()
    save_settings(installed_version=TOOL_VERSION, install_kind=kind, launcher_version=LAUNCHER_VERSION)
    return True


def mode_install():
    """Create the Win+R launchers (vpn, vpnoff)."""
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
        if FROZEN and install_fast(s, target):
            pass
        elif FROZEN:
            # the exe itself goes into the Win+R folder; vpnoff.cmd calls it with "off"
            dest = os.path.join(target, "vpn.exe")
            if os.path.abspath(sys.executable).lower() != dest.lower():
                shutil.copy2(sys.executable, dest)
            save_settings(installed_version=TOOL_VERSION)
            s.note(f"vpn.exe  →  {dest}")
            with open(os.path.join(target, "vpnoff.cmd"), "w", encoding="ascii", errors="replace") as f:
                f.write(f'@"{dest}" off\r\n')
            s.note("vpnoff.cmd  →  vpn.exe off")
            with contextlib.suppress(OSError):          # an old vpn.cmd would win over vpn.exe
                os.remove(os.path.join(target, "vpn.cmd"))
        elif running_installed() and os.path.exists(os.path.join(tool_home(), "launch.txt")):
            s.ok("already set up - Win+R → vpn runs this copy")
            out()
            return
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
    rows = [("vpn", "connect Ivanti if needed, then add routes"),
            ("vpn watch", "connect, then keep watching and auto-reconnect"),
            ("vpn routes", "only add routes"),
            ("vpn off", "remove the routes"),
            ("vpn setup", "save the TOTP secret"),
            ("vpn profile", "choose which Ivanti connection to use"),
            ("vpn config", "change settings (they stay when you update)"),
            ("vpn install", "create the Win+R launchers (vpn, vpnoff)"),
            ("vpn update", "update to the latest version from GitHub"),
            ("vpn rollback", "go back to the version before the last update"),
            ("vpn report", "collect a bug report (private details removed)"),
            ("vpn inspect", "dump Ivanti window controls"),
            ("vpn help", "show this list")]
    out(f"  {fg(GREY)}commands{RESET}")
    for k, (cmd, what) in enumerate(rows):
        br = "└" if k == len(rows) - 1 else "├"
        out(f"  {fg(GREY)}{br}{RESET} {fg(ACCENT)}{cmd:<13}{RESET}{what}")
    out()
    out(f"  {fg(GREY)}log: {LOG_FILE}{RESET}")
    out()


MODES = {"connect": "connect + split-tunnel", "watch": "connect + watch & auto-reconnect", "routes": "split-tunnel only",
         "off": "remove routes", "setup": "save TOTP secret", "inspect": "inspect Ivanti",
         "profile": "choose Ivanti connection", "install": "create Win+R launchers",
         "update": "update from GitHub", "rollback": "back to the previous version",
         "report": "collect a bug report", "config": "change settings",
         "help": "help"}


def winr_dir():
    return os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps")


def note_installed_version():
    """The installed copy remembers its version, so a newer downloaded vpn.exe can tell."""
    if running_installed() and load_settings().get("installed_version") != TOOL_VERSION:
        save_settings(installed_version=TOOL_VERSION)


def running_installed():
    here = os.path.dirname(os.path.abspath(sys.executable if FROZEN else sys.argv[0])).lower()
    return here in (winr_dir().lower(), tool_home().lower())


def offer_replace_installed():
    """vpn.exe run from Downloads (or anywhere) while an installed copy exists:
    if this one is newer (or the old-style install), offer to update the installed copy."""
    if not (FROZEN and msvcrt) or running_installed() or not is_installed():
        return
    st = load_settings()
    inst = st.get("installed_version")
    new_style = os.path.exists(os.path.join(tool_home(), "launch.txt"))
    if new_style and inst and ver_key(inst) >= ver_key(TOOL_VERSION):
        if ver_key(inst) > ver_key(TOOL_VERSION):
            say(f"Note: your installed copy (v{inst}) is newer than this one (v{TOOL_VERSION}).", GREY, GREY)
        return
    have = f"v{inst}" if inst else "an older version"
    q = (f"{fg(ACCENT)}?{RESET} Your Win+R copy is {have}. "
         f"Update it to this {BOLD}v{TOOL_VERSION}{RESET}?")
    end = time.time() + 20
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
    if ans == "y":
        mode_install()


def is_installed():
    return os.path.exists(os.path.join(winr_dir(), "vpn.exe"))


def offer_install():
    """vpn.exe started from somewhere else (e.g. Downloads) and Win+R isn't set up:
    offer it - unless you said No before."""
    if not (FROZEN and msvcrt) or is_installed() or load_settings().get("install_declined"):
        return
    if running_installed():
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
    save_settings(install_offered=True, install_declined=(ans != "y"))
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
    """Windows puts elevated programs in the old console (small font, white title bar, scrollbar).
    If this console was opened just for us (Win+R / double-click - not a cmd window you were
    using), reopen in Windows Terminal. We're already admin, so Windows Terminal starts as admin
    too: no second prompt. Not admin yet: need_admin() opens Windows Terminal itself."""
    if not is_admin() or CHILD:
        return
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


def main():
    args, unknown = [a.strip().lower().lstrip("/") for a in sys.argv[1:]], ""
    stem = os.path.splitext(os.path.basename(sys.argv[0]))[0].lower()
    if any(a in DELETE_FLAGS or "/" + a in DELETE_FLAGS for a in args) or \
            any(h in stem for h in DELETE_NAME_HINTS):
        mode = "off"
    else:
        mode = args[0] if args else "connect"
        if mode in ("app", "terminal"):          # from the app test versions: just connect here
            mode = "connect"
        elif mode not in MODES:
            unknown, mode = args[0], "help"

    with contextlib.suppress(Exception):
        note_installed_version()
        if FROZEN:
            for f in glob.glob(glob.escape(sys.executable) + ".old.*"):       # see make_room()
                with contextlib.suppress(OSError):
                    os.remove(f)
        if mode != "update":                             # that one does it itself, and waits for it
            background_launcher_update()
    maybe_move_to_terminal(mode)
    apply_config()
    apply_saved_accent()
    clear_screen()
    welcome(MODES[mode])
    if unknown and unknown not in ("-h", "--help", "?", "-?"):
        say(f"there is no command '{unknown[:30]}'", WHITE, YELLOW)
        out()
    if mode == "connect":
        offer_install()
        offer_replace_installed()
    if VT and mode in ("connect", "watch", "routes", "off"):
        out(CURSOR_HIDE, end="")   # hide cursor while animating

    try:
        {"connect": mode_connect, "watch": lambda: mode_connect(watch=True), "routes": lambda: mode_connect(routes_only=True),
         "off": mode_off, "setup": mode_setup, "profile": mode_profile, "install": mode_install, "update": mode_update, "inspect": mode_inspect,
         "report": mode_report, "rollback": mode_rollback, "config": mode_config,
         "help": mode_help}[mode]()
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
    if mode in ("update", "rollback", "report", "setup", "profile", "install", "help",
                "inspect") and own_window():
        hold_open()


def own_window():
    """True when this console window was opened just for us (Win+R), not a shell you typed in."""
    if os.name != "nt":
        return False
    try:
        pids = (wintypes.DWORD * 32)()
        n = ctypes.windll.kernel32.GetConsoleProcessList(pids, 32)
        names = {_proc_name(pids[i]).lower() for i in range(min(n, 32))}
    except Exception:
        return False
    return not (names & {"cmd.exe", "powershell.exe", "pwsh.exe", "bash.exe", "wsl.exe", "nu.exe", "code.exe"})


def hold_open(seconds=120):
    """Keep a Win+R window open so you can read the result."""
    if not msvcrt:
        return
    with contextlib.suppress(Exception):
        while msvcrt.kbhit():
            msvcrt.getwch()
    end = time.time() + seconds
    while time.time() < end:
        prompt_line(f"{fg(GREY)}  press any key to close · closes in {int(end - time.time()) + 1}s{RESET}")
        if msvcrt.kbhit():
            msvcrt.getwch()
            break
        time.sleep(0.1)
    out()


if __name__ == "__main__":
    main()
