"""Tests for vpn.py. No Ivanti, no VPN and no Windows needed:

    python -m unittest discover -s tests -v

tests/pages/*.txt are `vpn inspect` dumps of real Ivanti pages (names and addresses replaced).
FakeIvanti replays them: each press moves it to the next page, so whole logins run through the
real connect code, on a simulated clock.
"""
import ast
import importlib.util
import ipaddress
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
_spec = importlib.util.spec_from_file_location("vpn", os.path.join(ROOT, "vpn.py"))
vpn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vpn)
vpn.log = lambda text: None

LINE = re.compile(r"^(\w+)\s+('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")\s+id=(\S*)\s*class=(\S*)(.*)$")


def load_page(name):
    """A dump file -> the list of controls that vpn.snapshot() would return."""
    with open(os.path.join(HERE, "pages", name + ".txt"), encoding="utf-8") as f:
        rows = [LINE.match(x.rstrip("\n")) for x in f if x.strip()]
    ctls = []
    for y, m in enumerate(rows):
        pos = re.search(r"@(-?\d+),(-?\d+),(-?\d+),(-?\d+)", m.group(5))
        rect = tuple(map(int, pos.groups())) if pos else (0, y * 10, 100, y * 10 + 10)
        ctls.append(vpn.Ctl(ast.literal_eval(m.group(2)), m.group(1), m.group(3), m.group(4),
                            "[disabled]" not in m.group(5), rect))
    if any("@" in m.group(5) for m in rows):
        return ctls                                          # the dump has real positions
    groups = [c for c in ctls if c.ctype == "Group"]          # a connection's row spans its controls
    for k, g in enumerate(groups):
        bottom = groups[k + 1].rect[1] if k + 1 < len(groups) else g.rect[1] + 40
        g.rect = (0, g.rect[1], 100, bottom)
    return ctls


class Clock:
    """Stands in for the time module: sleeping costs nothing."""
    def __init__(self):
        self.now = 1_800_000_000.0

    def time(self):
        return self.now

    perf_counter = monotonic = time

    def sleep(self, s):
        self.now += s

    def strftime(self, fmt, *a):
        return time.strftime(fmt, *a) if a else "12:00:00"

    def localtime(self, t):
        return time.localtime(t)


class FakeIvanti:
    """script = [(page, {control name: next page number})]; 'after' = move on by itself."""

    def __init__(self, script, clock):
        self.script, self.clock, self.k = script, clock, 0
        self.pressed, self.codes, self.since, self.restarts = [], [], clock.now, 0
        self.tried = []

    def goto(self, k):
        self.k, self.since = k, self.clock.now

    def page(self):
        name, moves = self.script[self.k]
        if "after" in moves and self.clock.now - self.since >= moves["after"][0]:
            self.goto(moves["after"][1])
            return self.page()
        return name, moves

    def snapshot(self, hwnd):
        name = self.page()[0]
        return [] if name == "UP" else load_page(name)

    def adapter(self, strict=False):
        return "Juniper Networks Virtual Adapter" if self.page()[0] == "UP" else None

    def press(self, ctl):
        if ctl is None:
            return False
        self.pressed.append(ctl.name)
        moves = self.page()[1]
        if ctl.name in moves:
            self.goto(moves[ctl.name])
        return True

    covered = False
    works = vpn.WAYS + ("click",)

    def act(self, ctl, how, hwnd=0):
        """Like Ivanti: accepts every kind of press, but only some have an effect."""
        self.tried.append(how)
        if how == "click" and self.covered:
            raise vpn.Busy("covered", wait=60)
        return self.press(ctl) if how in self.works else True

    def fill(self, hwnd, box, code, step):
        self.codes.append(code)
        return True

    def restart(self, step, **kw):
        self.restarts += 1
        self.goto(0)


class FakeStep:
    def __init__(self):
        self.notes = []

    def note(self, text, color=None):
        self.notes.append(text)

    def update(self, text):
        pass


class LoginTest(unittest.TestCase):
    def login(self, script, profile="Office", tries=1, **settings):
        clock = Clock()
        self.ivanti = iv = FakeIvanti(script, clock)
        self.step = FakeStep()
        codes = iter(f"{n:06d}" for n in range(1, 50))
        patches = dict(time=clock, snapshot=iv.snapshot, press=iv.press, act=iv.act, tunnel_adapter=iv.adapter,
                       nx_fill_token=iv.fill, start_pulse=iv.restart, find_newux_hwnd=lambda: 1,
                       esc_pressed=lambda: False, fresh_code=lambda *a: next(codes),
                       screen_unavailable=lambda: "", STATS={"tokens_sent": 0}, WATCHING=False, GUARD=None,
                       _WAY={}, load_settings=dict, save_settings=lambda **k: None)
        patches.update(settings)
        vpn.nx_open_details.missing_since = 0
        with mock.patch.multiple(vpn, **patches):
            try:
                return vpn._connect_newux(self.step, profile, ["Office", "Test"], tries, "SECRET", True)
            finally:
                self.tokens = vpn.STATS["tokens_sent"]

    NORMAL = [("nx_disconnected", {"Connect": 1}),
              ("nx_connecting", {"after": (3, 2)}),
              ("nx_proceed", {"Proceed": 3}),
              ("nx_token", {"Connect": 4}),
              ("nx_connecting", {"after": (5, 5)}),
              ("UP", {})]

    def test_normal_login(self):
        self.assertIn("Juniper", self.login(self.NORMAL))
        self.assertEqual(self.ivanti.pressed, ["Connect", "Proceed", "Connect"])
        self.assertEqual(self.tokens, 1)
        self.assertEqual(self.ivanti.restarts, 0)

    def test_opens_the_details_from_the_list_first(self):
        self.login([("nx_list", {"Connection Menu": 1}), ("nx_menu", {"Connection Details": 2})] +
                   [(p, {k: (v[0], v[1] + 2) if k == "after" else v + 2 for k, v in m.items()})
                    for p, m in self.NORMAL])
        self.assertEqual(self.ivanti.pressed[:3], ["Connection Menu", "Connection Details", "Connect"])

    def test_layout_with_every_label_twice(self):
        self.login([("nx_disconnected_double_labels", {"Connect": 1}), ("UP", {})], profile="Office-D")
        self.assertEqual(self.ivanti.pressed, ["Connect"])

    def test_never_presses_connect_on_another_connection(self):
        with self.assertRaises(vpn.StepFailed):          # Office's details are open, Test is wanted
            self.login([("nx_disconnected", {"Connect": 1}), ("UP", {})], profile="Test")
        self.assertNotIn("Connect", self.ivanti.pressed)

    def test_timeout_page_1382_is_retried(self):
        self.login([("nx_error_1382", {"Retry": 1}), ("nx_token", {"Connect": 2}), ("UP", {})])
        self.assertEqual(self.ivanti.pressed, ["Retry", "Connect"])

    def test_timeout_page_gives_up_after_the_limit(self):
        with self.assertRaisesRegex(vpn.StepFailed, "still failing"):
            self.login([("nx_error_1382", {})])
        self.assertEqual(self.ivanti.pressed.count("Retry"), vpn.NX_ERROR_RETRIES)

    def test_old_sessions_are_replaced_row_first(self):
        self.login([("nx_select_session", {"Connect": 1}), ("UP", {})], ON_EXISTING_SESSION="replace")
        self.assertEqual(self.ivanti.pressed, ["203.0.113.7", "Connect"])

    def test_old_sessions_are_kept_when_asked(self):
        with self.assertRaisesRegex(vpn.StepFailed, "kept them"):
            self.login([("nx_select_session", {})], ON_EXISTING_SESSION="keep")
        self.assertEqual(self.ivanti.pressed, ["Cancel"])

    def test_a_window_that_never_reacts(self):
        with self.assertRaisesRegex(vpn.WindowDead, "details: Office"):
            self.login([("nx_disconnected", {})], press=lambda c: False)
        self.assertEqual((self.ivanti.restarts, self.tokens), (1, 0))

    def test_stuck_before_connect_is_cured_by_a_restart(self):
        real = FakeIvanti.press
        with mock.patch.object(FakeIvanti, "press", lambda iv, c: bool(iv.restarts) and real(iv, c)):
            self.login(self.NORMAL)
        self.assertEqual((self.ivanti.restarts, self.tokens), (1, 1))

    def test_suspended_is_left_alone(self):
        with self.assertRaises(vpn.Suspended):
            self.login([("nx_suspended", {})])
        self.assertEqual(self.ivanti.pressed, [])

    def test_waits_while_you_type_username_and_password(self):
        self.login([("nx_username", {"after": (60, 1)}), ("nx_token", {"Connect": 2}), ("UP", {})])
        self.assertEqual(self.ivanti.restarts, 0)
        self.assertEqual(self.ivanti.pressed, ["Connect"])       # only the token page's Connect

    def test_no_restart_while_the_server_checks_your_password(self):
        self.login([("nx_username", {"after": (20, 1)}), ("nx_sign_in_no_box", {"after": (40, 2)}),
                    ("nx_token", {"Connect": 3}), ("UP", {})])
        self.assertEqual(self.ivanti.restarts, 0)

    def test_missing_token_box_restarts_ivanti(self):
        with self.assertRaisesRegex(vpn.StepFailed, "still broken"):
            self.login([("nx_sign_in_no_box", {})])
        self.assertEqual(self.ivanti.restarts, vpn.MAX_RESTARTS)

    def test_connect_is_pressed_again_when_nothing_happens(self):
        self.login([("nx_disconnected", {"after": (20, 1)}), ("nx_token", {"Connect": 2}), ("UP", {})])
        self.assertEqual(self.ivanti.pressed, ["Connect", "Connect", "Connect"])

    def test_login_when_advanced_details_was_left_open(self):
        page = [c for c in load_page("nx_connected_advanced") if not c.name.startswith(("Disconnect", "Suspend"))]
        real = FakeIvanti.snapshot
        with mock.patch.object(FakeIvanti, "snapshot", lambda s, h: page if s.k == 0 else real(s, h)):
            self.login([("nx_connected_advanced", {"Connection Information": 1}), ("nx_disconnected", {"Connect": 2}), ("UP", {})])
        self.assertEqual(self.ivanti.pressed, ["Connection Information", "Connect"])

    # ---- account lockout protection: the tests that matter most
    def test_rejected_token_is_sent_only_once_per_automatic_try(self):
        with self.assertRaisesRegex(vpn.StepFailed, "token rejected"):
            self.login([("nx_token", {})], tries=1)
        self.assertEqual((self.tokens, len(self.ivanti.codes)), (1, 1))

    def test_never_sends_the_same_code_twice(self):
        with self.assertRaises(vpn.StepFailed):
            self.login([("nx_token", {})], tries=3)
        self.assertEqual(self.tokens, 3)
        self.assertEqual(len(set(self.ivanti.codes)), 3)

    def test_credential_errors_are_never_retried(self):
        page = load_page("nx_error_1382")
        for c in page:
            c.name = c.name.replace("User input timeout. (1382)", "Authentication failed. (1319)") \
                .replace("(1382) User input timeout.", "(1319) Authentication failed.")
        with mock.patch.object(FakeIvanti, "snapshot", lambda *a: page):
            with self.assertRaisesRegex(vpn.StepFailed, "not retrying"):
                self.login([("nx_error_1382", {})])
        self.assertNotIn("Retry", self.ivanti.pressed)

    def test_watch_mode_stops_at_once_when_the_screen_is_off(self):
        with self.assertRaises(vpn.ScreenLocked):
            self.login(self.NORMAL, WATCHING=True, screen_unavailable=lambda: "off")
        self.assertEqual(self.ivanti.pressed, [])


class PageTest(unittest.TestCase):
    def test_details_in_every_layout(self):
        for page, want in {"nx_disconnected": ("Office", "disconnected"),
                           "nx_connecting": ("Office", "connecting"),
                           "nx_connected": ("Office", "connected"),
                           "nx_suspended": ("Office", "suspended"),
                           "nx_error_1382": ("Office", "failed"),
                           "nx_disconnected_double_labels": ("Office-D", "disconnected"),
                           "nx_token": (None, None)}.items():
            with self.subTest(page):
                self.assertEqual(vpn.nx_details(load_page(page)), want)

    def test_classic_buttons_belong_to_their_row(self):
        def c(ctype, name, y):
            return vpn.Ctl(name, ctype, "", "", True, (0, y, 100, y + 20))
        snap = [c("Text", "Office", 100), c("Text", "Connected", 130), c("Button", "Disconnect", 110),
                c("Text", "Test", 200), c("Text", "Disconnected", 230), c("Button", "Connect", 210)]
        row, status = vpn.s_profile_row(snap, "Office", ["Office", "Test"])
        self.assertEqual((sorted(row), status), (["disconnect"], "connected"))
        row, status = vpn.s_profile_row(snap, "Test", ["Office", "Test"])
        self.assertEqual((sorted(row), status), (["connect"], "disconnected"))


class ClassicTest(unittest.TestCase):
    def test_disconnect_button_of_the_real_window(self):
        row, status = vpn.s_profile_row(load_page("classic_connected"), "Office", ["Office"])
        self.assertIn("disconnect", row)
        self.assertEqual(status, "connected")


class FakeMenu:
    """Behaves like an open Windows menu: arrow keys move the highlight, Enter chooses."""
    def __init__(self, items):
        self.root, self.open, self.at, self.chosen = items, [items], [None], None

    def key(self, vk):
        menu, at = self.open[-1], self.at[-1]
        if vk == vpn.VK_DOWN:
            self.at[-1] = 0 if at is None else (at + 1) % len(menu)
        elif vk == vpn.VK_RIGHT and at is not None and menu[at][1]:
            self.open.append(menu[at][1])
            self.at.append(0)
        elif vk == vpn.VK_RETURN and at is not None:
            self.chosen = menu[at][0]

    def highlighted(self, menu, pos):
        return any(m is menu and a == pos for m, a in zip(self.open, self.at))

    def is_open(self, menu):
        return any(m is menu for m in self.open)


class ClassicMenuTest(unittest.TestCase):
    WANTED = "Advanced Connection Details"

    def menu(self):
        return FakeMenu([("&Connections", [("Disconnect", None), ("Suspend", None), ("Ad&vanced Connection Details...\t", None),
                                           ("Edit", None), ("Delete", None), ("Forget Saved Settings", None)]),
                         ("Logs", [("Save As...", None)]), ("UI Mode", [("New-UX", None)]), ("Close", None)])

    def choose(self, m, wanted=WANTED, **replace):
        path, seen = vpn.find_menu_path(m.root, wanted, len, lambda x, k: x[k][0], lambda x, k: x[k][1])
        if not path:
            return seen
        how = dict(count=len, highlighted=m.highlighted, is_open=m.is_open, key=m.key)
        how.update(replace)
        with mock.patch.object(vpn, "time", Clock()):
            return vpn.choose_menu_path(path, **how)

    def test_chooses_exactly_the_right_item(self):
        m = self.menu()
        self.assertTrue(self.choose(m))
        self.assertIn("vanced Connection Details", m.chosen)

    def test_missing_item_is_reported(self):
        self.assertIn("Delete", self.choose(self.menu(), wanted="Something else"))

    def test_nothing_is_chosen_when_the_highlight_is_elsewhere(self):
        m = self.menu()                                          # e.g. the pointer rests on 'Delete'
        def key(vk):
            m.key(vk)
            if len(m.open) == 2:
                m.at[-1] = 4
        self.assertFalse(self.choose(m, key=key))
        self.assertIsNone(m.chosen)

    def test_nothing_is_chosen_when_the_submenu_does_not_open(self):
        m = self.menu()
        self.assertFalse(self.choose(m, key=lambda vk: vk != vpn.VK_RIGHT and m.key(vk)))
        self.assertIsNone(m.chosen)


class ColourTest(unittest.TestCase):
    def test_every_press_changes_the_colour_and_reaches_all(self):
        saved = {}
        with mock.patch.multiple(vpn, load_settings=lambda: saved, save_settings=saved.update,
                                 ACCENT=vpn.ACCENTS["sky"]):
            names = []
            for _ in range(12):
                before = vpn.ACCENT
                names.append(vpn.next_accent())
                self.assertNotEqual(vpn.ACCENT, before)
                self.assertEqual(saved["accent"], names[-1])
        self.assertEqual(set(names), set(vpn.ACCENTS) | {"random"})


class SessionTest(unittest.TestCase):
    H8 = 8 * 3600

    def test_time_formats(self):
        for text, want in {"00d 07h 56m 40s": 28600, "7h 58m 21s": 28701, "1m 39s": 99, "1d 02h": 93600,
                           "0s": 0, "VPN": None, "": None, "31 MB": None, "10.0.0.10": None}.items():
            self.assertEqual(vpn.parse_span(text), want, text)

    def test_both_ivanti_versions_add_up_to_the_limit(self):
        for page in ("nx_connected_advanced", "classic_advanced"):
            self.assertEqual(sum(vpn.s_session(load_page(page))), self.H8, page)
        self.assertIsNone(vpn.s_session(load_page("nx_connected")))

    def read(self, script, profile="Office", works=FakeIvanti.works, mouse=False, prefs=None):
        clock = Clock()
        self.iv = iv = FakeIvanti(script, clock)
        iv.works = works
        vpn.nx_open_details.missing_since = 0
        self.prefs = {} if prefs is None else prefs
        with mock.patch.multiple(vpn, time=clock, snapshot=iv.snapshot, press=iv.press, act=iv.act, _WAY={},
                                 load_settings=lambda: self.prefs, save_settings=lambda **k: self.prefs.update(k)):
            return vpn.nx_read_session(1, profile, ["Office", "Test"], mouse=mouse), iv.pressed

    OPEN_CLOSE = [("nx_connected", {"Advanced Details": 1}), ("nx_connected_advanced", {"Connection Information": 0})]

    def test_a_press_that_does_nothing_is_noticed(self):
        for way in vpn.WAYS[1:]:       # real case: invoke is accepted, nothing opens
            found, _ = self.read(self.OPEN_CLOSE, works=(way,))
            self.assertEqual(sum(found), self.H8, way)
            self.assertEqual(self.iv.tried[-1], way)              # and it went straight to what works

    def test_mouse_only_when_allowed_and_last(self):
        self.assertIsNone(self.read(self.OPEN_CLOSE, works=("click",))[0])
        self.assertNotIn("click", self.iv.tried)
        self.assertEqual(sum(self.read(self.OPEN_CLOSE, works=("click",), mouse=True)[0]), self.H8)
        self.assertEqual(self.iv.tried.index("click"), len(vpn.WAYS))

    def test_goes_straight_to_what_worked_last_time(self):
        self.read(self.OPEN_CLOSE, works=("click",), mouse=True)
        self.read(self.OPEN_CLOSE, works=("click",), mouse=True, prefs=self.prefs)
        self.assertEqual(self.iv.tried[0], "click")

    def test_covered_window_is_tried_later_without_the_useless_ways(self):
        prefs = {"ways": {"Advanced Details": "click"}}
        with mock.patch.object(FakeIvanti, "covered", True), self.assertRaises(vpn.Busy):
            self.read(self.OPEN_CLOSE, works=("click",), mouse=True, prefs=prefs)
        self.assertEqual(self.iv.tried, ["click"])
        self.assertEqual(prefs["ways"], {"Advanced Details": "click"})      # not forgotten

    def test_a_way_that_stopped_working_is_forgotten(self):
        prefs = {"ways": {"Advanced Details": "click"}}
        self.assertIsNone(self.read(self.OPEN_CLOSE, works=("expand",), mouse=True, prefs=prefs)[0])
        self.assertEqual(sum(self.read(self.OPEN_CLOSE, works=("expand",), mouse=True, prefs=prefs)[0]), self.H8)

    def test_asks_ivanti_only_when_needed(self):
        known = {"server_limits": {"Office": self.H8}}
        self.watch(hours=1, settings=dict(known))
        self.assertEqual(self.asked, 0)                          # our own login, limit known
        self.watch(hours=1, settings=dict(known), start_now=False)
        self.assertEqual(self.asked, 1)                          # someone else's login: ask once
        self.watch(hours=1)
        self.assertEqual(self.asked, 1)                          # limit unknown: ask once

    def test_waits_with_the_mouse_until_you_are_idle(self):
        now = Clock().now
        self.watch(hours=1, start_now=False, busy=30, settings={
            "server_limits": {"Office": self.H8}, "session_end": {"profile": "Office", "at": now + 3600}})
        self.assertEqual(self.asked, 31)                         # kept trying, then stopped asking
        self.assertTrue(any("session ends ~" in r for r in self.rows))   # remembered time meanwhile
        self.assertNotIn("~", self.rows[-2])

    def test_a_longer_session_than_expected_is_noticed(self):
        self.watch(hours=3, settings={"server_limits": {"Office": 3600}})
        self.assertEqual(self.settings["server_limits"]["Office"], self.H8)

    def test_reads_and_folds_the_details_away_again(self):
        found, pressed = self.read([("nx_connected", {"Advanced Details": 1}),
                                    ("nx_connected_advanced", {"Connection Information": 0})])
        self.assertEqual(sum(found), self.H8)
        self.assertEqual(pressed, ["Advanced Details", "Connection Information"])

    def test_checks_the_name_even_if_advanced_details_was_open(self):
        found, pressed = self.read([("nx_connected_advanced", {"Connection Information": 1}),
                                    ("nx_connected", {"Advanced Details": 0})])
        self.assertEqual(sum(found), self.H8)
        self.assertEqual(pressed[0], "Connection Information")

    def test_never_reads_another_connection(self):
        found, pressed = self.read([("nx_connected", {"Advanced Details": 1}), ("nx_connected_advanced", {})],
                                   profile="Test")
        self.assertIsNone(found)
        self.assertNotIn("Advanced Details", pressed)

    # ---- the real watch loop on a simulated clock
    def watch(self, keys=(), limit=H8, hours=9, start_now=True, disconnects=True, readable=True, settings=None, busy=0,
              suspend=None, fail_logins=False, take_over=None,
              update=None, resume=None, dead=None, no_login=None, back=(), read=None, refuse=False):
        clock = Clock()
        self.asked = 0
        t0, settings, events, rows = clock.now, settings if settings is not None else {}, [], []
        vpnstate = {"since": clock.now, "logins": [], "cuts": 0}
        keys = [(t0 + t, k) for t, k in keys] + [(t0 + hours * 3600, "\x1b")]

        def adapter(strict=False):
            since = vpnstate["since"]
            if since and clock.now - since >= limit:
                vpnstate["since"] = None                      # the server ends the session
            return "Juniper Networks Virtual Adapter" if vpnstate["since"] and not suspended() else None

        def suspended():
            return bool(suspend) and suspend[0] <= clock.now - t0 < suspend[1]

        def step_vpn(**kw):
            if suspended():
                vpn.STATS["suspended"] = True
                return False
            vpnstate["tries"] = vpnstate.get("tries", []) + [round(clock.now - t0)]
            if dead and dead[0] <= clock.now - t0 < dead[1]:    # lid closed: Ivanti's window doesn't react
                clock.sleep(180)
                vpn.STATS["window_dead"] = True
                return False
            clock.sleep(20)
            if refuse:                                          # the password is wrong: no code was asked for
                vpn.STATS["refused"] = True
                return False
            if no_login and clock.now - t0 < no_login:          # failed before a code was sent
                return False
            if fail_logins:                                    # a code was sent, but no tunnel
                vpn.STATS["tokens_sent"] += 1
                vpnstate["logins"].append(clock.now - t0)
                return False
            vpnstate["since"] = clock.now
            vpnstate["logins"].append(clock.now - t0)
            vpn.STATS["session_start"] = clock.now
            vpn.DASH.set_row("VPN", None, "Connected · Juniper Networks Virtual Adapter")
            return True

        def disconnect(profile, names):
            if disconnects:
                vpnstate["since"], vpnstate["cuts"] = None, vpnstate["cuts"] + 1
            return disconnects

        def ivanti_says(profile, names):
            self.asked += 1
            if self.asked <= busy:
                raise vpn.Busy
            left = limit - (clock.now - vpnstate["since"])
            counted_from = max(vpnstate["since"], t0 + suspend[1] if suspend else 0)
            return (left, clock.now - counted_from) if readable else None     # as Ivanti does it

        class Screen:
            flash, act, idle = None, None, ""
            rows = {"VPN": (None, "Connected · Juniper Networks Virtual Adapter", None)}
            def set_row(self, label, color, text, secs=None):
                self.rows[label] = (color, text, secs)
                if label == "Watch" and text not in rows:
                    rows.append(text)
            def event(self, text, color=None):
                events.append((round(clock.now - t0), text))
            redraw = lambda self: None
            unsay = lambda self, *starts, **kw: Lines(events).unsay(*starts, **kw)

        ups = types.SimpleNamespace(ver=update, notes=["something new"], tick=lambda: None)
        self.installed, self.restarted = [], None

        def install(ver, show):
            show("downloading")
            self.installed.append(round(clock.now - t0))
            if ver == "bad":
                raise OSError("no network")

        def go_on(info):
            self.restarted = info
            raise SystemExit

        class Lines:                                          # the real Dash.unsay on our list
            unsay = vpn.Dash.unsay
            def __init__(self, events):
                self.events = events

        nif = types.SimpleNamespace(index=1, alias="Wi-Fi", gateway="192.168.1.1")
        slow = clock.sleep
        clock.sleep = lambda s: slow(max(s, 0.5))
        kb = types.SimpleNamespace(kbhit=lambda: bool(keys) and clock.now >= keys[0][0],
                                   getwch=lambda: keys.pop(0)[1])
        with mock.patch.multiple(
                vpn, time=clock, msvcrt=kb, DASH=Screen(), WATCHING=False, tunnel_adapter=adapter, step_vpn=step_vpn,
                disconnect_ivanti=disconnect, read_session=read or ivanti_says, classic_read_session=lambda p: None,
                ivanti_profiles=lambda: [("Office", "vpn.example.com")], load_settings=lambda: settings,
                save_settings=lambda **kw: settings.update(kw), start_display_watch=lambda: None,
                screen_unavailable=lambda: "", reach_check=lambda h: (True, ""), vpn_server_host=lambda *a: "x",
                internet_interfaces=lambda: [nif], forward_table=lambda: [], plan=lambda *a: ({}, [], []),
                step_routes=lambda **kw: nif, step_check=lambda n: None, taskbar=lambda s: None,
                totp_secret=lambda: "S", TOKEN_FAILS=[], UPDATE=ups, install_update=install,
                continue_in_new_version=go_on, RESUME=resume or {}, out=lambda *a, **k: None,
                idle_seconds=lambda: min([999] + [clock.now - t0 - b for b in back if clock.now - t0 >= b]),
                ONE=types.SimpleNamespace(asked=lambda: take_over is not None and clock.now - t0 >= take_over),
                STATS={"tokens_sent": 0, "session_start": clock.now if start_now else None}):
            try:
                self.result = vpn.watch_loop(nif)
            except SystemExit:
                self.result = "restarted"
        self.events, self.rows, self.settings, self.vpnstate = events, rows, settings, vpnstate
        return [t for _, t in events]

    def test_a_whole_night(self):
        texts = self.watch()
        self.assertEqual(self.settings["server_limits"], {"Office": self.H8})
        warned = [t for t, x in self.events if "ends this session" in x]
        self.assertEqual(len(warned), 1)
        self.assertAlmostEqual(warned[0], self.H8 - 600, delta=15)
        self.assertIn("session limit reached (8h 00m) - reconnecting", texts)
        self.assertNotIn("VPN dropped - reconnecting", texts)
        self.assertEqual(len(self.vpnstate["logins"]), 1)

    def session_ends(self, row):
        """'session ends 04:50' in a Watch row -> seconds after the start of the test."""
        t0 = time.localtime(Clock().now)
        h, m = map(int, re.search(r"session ends ~?(\d\d):(\d\d)", row).groups())
        return ((h * 60 + m) - (t0.tm_hour * 60 + t0.tm_min)) % 1440 * 60

    def only_true_ends(self):
        """At no moment was another end shown, and there was one warning, 10 minutes before the real end."""
        for row in self.rows:
            if "session ends" in row:
                end = self.session_ends(row)
                self.assertLess(min(abs(end - self.H8), abs(end - 2 * self.H8)), 121, row)
        warned = [t for t, x in self.events if "ends this session" in x]
        self.assertEqual(len(warned), 1, self.events)
        self.assertAlmostEqual(warned[0], self.H8 - 600, delta=30)

    def test_suspend_and_resume_does_not_shorten_anything(self):
        """30 Dec: suspended after 6 h, then 'limit 1h 37m' was used for the next login as well."""
        for own_login in (True, False):
            with self.subTest(own_login=own_login):
                texts = self.watch(hours=10, start_now=own_login, suspend=(6 * 3600, 6 * 3600 + 210))
                self.assertIn("Resumed", texts)
                said = [x for t, x in self.events if 6 * 3600 <= t < 6 * 3600 + 200]
                self.assertEqual(said, ["suspended by you - press Resume in Ivanti, or c here to reconnect"])
                self.assertEqual(len(self.vpnstate["logins"]), 1)            # at 8 h, not before
                self.assertAlmostEqual(self.session_ends(self.rows[-2]), 2 * self.H8, delta=120)
                self.assertEqual(self.settings["server_limits"], {"Office": self.H8})
                self.only_true_ends()

    def test_tool_started_after_a_resume(self):
        """The hard case: nobody saw the login or the suspend, only the misleading duration."""
        self.watch(hours=10, start_now=False, suspend=(-600, -300))
        self.assertAlmostEqual(self.session_ends(self.rows[-2]), 2 * self.H8, delta=120)
        self.only_true_ends()

    def test_a_wrong_limit_from_an_earlier_version_is_ignored(self):
        self.watch(hours=1, settings={"session_limits": {"Office": 5860}})
        self.assertAlmostEqual(self.session_ends(self.rows[-2]), self.H8, delta=60)

    def test_c_twice_gives_a_full_new_session(self):
        texts = self.watch(keys=[(7200, "c"), (7202, "c")], hours=9.5)
        self.assertEqual(self.vpnstate["cuts"], 1)
        self.assertEqual(len(self.vpnstate["logins"]), 1)       # 8 h from then on, not from the start
        self.assertNotIn("VPN dropped - reconnecting", texts)

    def test_c_once_does_nothing(self):
        self.watch(keys=[(7200, "c"), (7300, "c")], hours=3)
        self.assertEqual((self.vpnstate["cuts"], self.vpnstate["logins"]), (0, []))

    def test_failed_disconnect_keeps_the_session(self):
        texts = self.watch(keys=[(60, "c"), (61, "c")], hours=1, disconnects=False)
        self.assertTrue(any("couldn't disconnect" in t for t in texts))
        self.assertEqual(self.vpnstate["logins"], [])

    def test_works_as_before_when_the_time_cannot_be_read(self):
        texts = self.watch(readable=False)
        self.assertIn("VPN dropped - reconnecting", texts)
        self.assertFalse(any("session" in t for t in texts))

    def test_restarting_the_tool_keeps_the_session_end(self):
        now = Clock().now
        saved = {"server_limits": {"Office": self.H8}, "session_end": {"profile": "Office", "at": now + 7000}}
        self.watch(readable=False, start_now=False, hours=1, settings=saved)
        self.assertIn("session ends ~" + time.strftime("%H:%M", time.localtime(now + 7000)), self.rows[-2])
        saved["session_end"]["profile"] = "Test"                   # another connection's login says nothing
        self.watch(readable=False, start_now=False, hours=1, settings=saved)
        self.assertFalse(any("session ends" in r for r in self.rows))

    def test_no_code_is_used_twice_across_connects(self):
        clock = Clock()
        totp = types.SimpleNamespace(interval=30, now=lambda: f"{int(clock.now // 30) % 10**6:06d}")
        saved = {}
        with mock.patch.multiple(vpn, time=clock, STATS={"tokens_sent": 0}, load_settings=lambda: saved,
                                 save_settings=lambda **kw: saved.update(kw)), \
                mock.patch.dict(sys.modules, pyotp=types.SimpleNamespace(TOTP=lambda s: totp)):
            first = vpn.fresh_code("S", "", FakeStep())
            self.assertNotEqual(vpn.fresh_code("S", "", FakeStep()), first)
            third = vpn.fresh_code("S", "", FakeStep())
            vpn.STATS.clear()                                  # another window, or the tool restarted
            self.assertNotEqual(vpn.fresh_code("S", "", FakeStep()), third)
            self.assertNotIn(third, repr(saved))               # the code itself is never written down


    # ---- lockout protection, also with two windows
    def test_stops_after_two_failed_codes(self):
        self.watch(limit=600, hours=3, fail_logins=True)
        self.assertIs(self.result, False)
        self.assertEqual(len(self.vpnstate["logins"]), vpn.WATCH_MAX_TOKEN_FAILS)

    def test_failed_codes_of_another_window_count_too(self):
        earlier = {"token_fails": [Clock().now - 60]}
        self.watch(limit=600, hours=3, fail_logins=True, settings=earlier)
        self.assertIs(self.result, False)
        self.assertEqual(len(self.vpnstate["logins"]), 1)
        self.watch(limit=600, hours=3, fail_logins=True, settings={"token_fails": [Clock().now - 3700]})
        self.assertEqual(len(self.vpnstate["logins"]), 2)          # more than an hour ago: forgotten

    def test_failed_codes_count_even_if_the_settings_cannot_be_saved(self):
        with mock.patch.multiple(vpn, TOKEN_FAILS=[], load_settings=dict, save_settings=lambda **kw: None):
            vpn.note_token_fails(2)
            self.assertEqual(len(vpn.recent_token_fails()), 2)

    # ---- updating from the watch screen
    def test_u_twice_updates_and_tells_the_new_version_everything(self):
        self.watch(hours=3, update="20990101", keys=[(3600, "u"), (3605, "u")], suspend=None)
        self.assertEqual(self.result, "restarted")
        self.assertAlmostEqual(self.installed[0], 3605, delta=2)
        info, t0 = self.restarted, Clock().now
        self.assertEqual((info["from"], info["to"], info["reconnects"]), (vpn.TOOL_VERSION, "20990101", 0))
        self.assertAlmostEqual(info["up_since"], t0, delta=30)
        self.assertAlmostEqual(info["end"], t0 + self.H8, delta=60)
        self.assertEqual(self.vpnstate["cuts"], 0)                 # the VPN isn't touched

    def test_u_and_esc_or_nothing_changes_nothing(self):
        for keys in ([(60, "u"), (65, "\x1b")], [(60, "u"), (200, "u"), (300, "n")], [(60, "u")]):
            self.watch(hours=1, update="20990101", keys=keys)
            self.assertIs(self.result, True)                       # watched to the end
            self.assertEqual(self.installed, [])
        self.watch(hours=1, keys=[(60, "u"), (65, "u")])           # no update there
        self.assertEqual(self.installed, [])

    def test_no_update_while_suspended(self):
        self.watch(hours=1, update="20990101", suspend=(600, 1200), keys=[(700, "u"), (705, "u")])
        self.assertEqual(self.installed, [])

    def test_failed_update_keeps_watching(self):
        texts = self.watch(hours=1, update="bad", keys=[(60, "u"), (65, "u")])
        self.assertIs(self.result, True)
        self.assertEqual(texts[-2], f"couldn't update: OSError: no network - still on v{vpn.TOOL_VERSION}")

    def test_the_new_version_carries_on(self):
        now = Clock().now
        texts = self.watch(hours=1, start_now=False, resume={
            "from": "20261231", "up_since": now - 7200, "reconnects": 2, "end": now + 9000, "approx": False})
        self.assertEqual(self.asked, 0)                            # Ivanti isn't disturbed
        self.assertEqual(texts[1:-1], [f"Updated v20261231 → v{vpn.TOOL_VERSION} · still watching"])
        self.assertIn("up 2h 00m · session ends " + time.strftime("%H:%M", time.localtime(now + 9000))
                      + " · 2 reconnects", " ".join(self.rows))

    # ---- 1 Jan: the session ended at 8:00 with the lid closed, and c did nothing
    def test_lid_closed_is_not_a_failure_and_it_tries_when_you_are_back(self):
        texts = self.watch(limit=600, hours=9, dead=(0, 8 * 3600), back=[8 * 3600 + 100])
        self.assertIs(self.result, True)                           # never gave up
        self.assertFalse([t for t in texts if "Reconnect failed" in t])
        self.assertEqual(len([t for t in texts if "doesn't react" in t]), 1)     # said once, not all night
        self.assertIn("you're back - trying again", texts)
        self.assertAlmostEqual(self.vpnstate["logins"][0], 8 * 3600 + 120, delta=5)

    def test_c_tries_again_at_once(self):
        texts = self.watch(limit=600, hours=1, no_login=900, keys=[(1000, "c")])
        self.assertIn("trying again (you pressed c)", texts)
        self.assertAlmostEqual(self.vpnstate["logins"][0], 1020, delta=3)
        self.watch(limit=600, hours=2, dead=(0, 1000), keys=[(1100, "c")])
        self.assertAlmostEqual(self.vpnstate["logins"][0], 1120, delta=3)

    def test_server_down_all_night(self):
        texts = self.watch(limit=600, hours=9, no_login=7 * 3600)
        self.assertIs(self.result, True)                           # never gave up
        self.assertLess(self.vpnstate["logins"][0], 7 * 3600 + 960)
        self.assertEqual(len([t for t in texts[:texts.index(next(t for t in texts if "Back online" in t))]
                              if "failed" in t]), 5)               # 4 + "going on": not a line every 15 minutes
        gaps = [b - a for a, b in zip(self.vpnstate["tries"], self.vpnstate["tries"][1:])]
        self.assertTrue(all(g >= 900 for g in gaps[5:20]), gaps)

    def test_an_unexpected_error_does_not_lead_to_quick_retries(self):
        with mock.patch.object(vpn, "recent_token_fails", side_effect=RuntimeError("surprise")):
            self.watch(limit=600, hours=1, no_login=9999)
        gaps = [b - a for a, b in zip(self.vpnstate["tries"], self.vpnstate["tries"][1:])]
        self.assertGreaterEqual(min(gaps), vpn.WATCH_BACKOFF[1])

    def test_a_refused_password_is_not_tried_again_and_again(self):
        self.watch(limit=600, hours=9, refuse=True)
        self.assertIs(self.result, False)
        self.assertEqual(len(self.vpnstate["tries"]), vpn.WATCH_MAX_TOKEN_FAILS)

    def test_one_failed_login_keeps_the_limit_of_five(self):
        with mock.patch.object(vpn, "WATCH_MAX_TOKEN_FAILS", 99):
            self.watch(limit=600, hours=9, refuse=True)
        self.assertIs(self.result, False)
        self.assertEqual(len(self.vpnstate["tries"]), vpn.WATCH_MAX_FAILS)

    def test_c_does_not_weaken_the_lockout_protection(self):
        self.watch(limit=600, hours=3, fail_logins=True, keys=[(t, "c") for t in range(630, 2000, 7)])
        self.assertIs(self.result, False)
        self.assertEqual(len(self.vpnstate["logins"]), vpn.WATCH_MAX_TOKEN_FAILS)

    def test_no_automatic_try_after_a_failed_code(self):
        self.watch(limit=600, hours=3, fail_logins=True, back=[650, 660, 670])
        self.assertGreater(self.vpnstate["logins"][1] - self.vpnstate["logins"][0], vpn.WATCH_BACKOFF[0])

    def test_a_covered_ivanti_is_not_tried_forever(self):
        tries = []

        def read(profile, names):
            tries.append(1)
            raise vpn.Busy("covered by another window", wait=60)
        self.watch(hours=5, start_now=False, read=read)
        self.assertEqual(len(tries), 3)

    def test_hands_over_to_another_window(self):
        texts = self.watch(hours=1, take_over=600)
        self.assertIs(self.result, True)
        self.assertEqual(texts[-1], "another VPN Tool window took over - stopped watching here")
        self.assertAlmostEqual(self.events[-1][0], 600, delta=2)
        self.assertEqual(self.vpnstate["cuts"], 0)                 # the VPN itself isn't touched


class OneCopyTest(unittest.TestCase):
    OTHER = """
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("vpn", sys.argv[1])
vpn = importlib.util.module_from_spec(spec); spec.loader.exec_module(vpn)
one = vpn.OneCopy(); one.NAME = sys.argv[2]
print(one.acquire(), flush=True)
if sys.argv[3] == "crash":
    sys.stdin.readline(); import os; os._exit(3)
end = time.time() + 20
while not one.asked() and time.time() < end:
    time.sleep(0.05)
print("asked" if one.asked() else "timeout", flush=True)
one.release()
sys.stdin.readline()
"""

    def other(self, name, how):
        p = subprocess.Popen([sys.executable, "-c", self.OTHER, os.path.join(ROOT, "vpn.py"), name, how],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdin.close(), p.stdout.close()))
        self.assertEqual(p.stdout.readline().strip(), "True")
        return p

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_two_real_processes(self):
        one = vpn.OneCopy()
        one.NAME = f"Local\\VPNToolTest{os.getpid()}"
        p = self.other(one.NAME, "watch")
        self.assertFalse(one.acquire())
        one.ask()
        self.assertTrue(one.acquire(10))
        self.assertEqual(p.stdout.readline().strip(), "asked")
        self.assertFalse(one.asked())                              # the request was for the other one
        one.release()

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_a_crashed_window_does_not_block(self):
        one = vpn.OneCopy()
        one.NAME = f"Local\\VPNToolCrash{os.getpid()}"
        p = self.other(one.NAME, "crash")
        self.assertFalse(one.acquire())
        p.stdin.write("\n")
        p.stdin.flush()
        self.assertTrue(one.acquire(10))
        one.release()

    def ask(self, key, free_after=3):
        """only_one() while another window is running; it hands over after `free_after` more tries."""
        clock, did = Clock(), []
        tries = iter([False] * 2 + [False] * free_after + [True] * 99)
        one = types.SimpleNamespace(acquire=lambda wait=0: (clock.sleep(wait), next(tries))[1],
                                    ask=lambda on=True: did.append(on))
        keys = [key] if key else []
        kb = types.SimpleNamespace(kbhit=lambda: bool(keys), getwch=lambda: keys.pop(0))
        with mock.patch.multiple(vpn, time=clock, msvcrt=kb, ONE=one, out=lambda *a, **k: None,
                                 esc_pressed=lambda: False):
            try:
                vpn.only_one()
                return "go on", did
            except SystemExit:
                return "closed", did

    def test_the_question(self):
        self.assertEqual(self.ask("y"), ("go on", [True]))
        self.assertEqual(self.ask("n"), ("closed", []))
        self.assertEqual(self.ask("\r"), ("closed", []))
        self.assertEqual(self.ask(None, free_after=999), ("closed", []))    # nobody there: leave it alone
        self.assertEqual(self.ask(None, free_after=5), ("go on", []))       # closed meanwhile


class ConfigTest(unittest.TestCase):
    def test_values(self):
        values, problems = vpn.read_config(
            "# comment\nkeep_on_vpn = 203.0.113.0/24, 198.51.100.7   # office\nWatch_Interval=30\n"
            "focus_guard = no\n#ivanti_ui = classic\nproxy = \"http://proxy.example.com:8080\"\nminimize_ivanti =\n")
        self.assertEqual(problems, [])
        self.assertEqual(values, {"KEEP_ON_VPN": ["203.0.113.0/24", "198.51.100.7/32"], "WATCH_INTERVAL": 30,
                                  "FOCUS_GUARD": False, "PROXY": "http://proxy.example.com:8080"})

    def test_mistakes_are_reported_and_change_nothing(self):
        values, problems = vpn.read_config(
            "watch_interval = 0\nivanti_ui = new\nwatch_intervall = 9\nhello\n"
            "keep_on_vpn = 203.0.113.0/24, vpn.example.com, 0.0.0.0/0, ::/0\nWATCH_MAX_TOKEN_FAILS = 9\n")
        self.assertEqual(values, {"KEEP_ON_VPN": ["203.0.113.0/24"]})     # the good entry still counts
        self.assertEqual([p.split(":")[0] for p in problems],
                         ["line 1", "line 2", "line 3", "line 4", "line 5", "line 5", "line 5", "line 6"])
        self.assertNotIn("vpn.example.com", " ".join(problems))           # problems end up in reports

    def test_every_example_and_default_is_valid(self):
        for name, const, parse, example, _ in vpn.OPTIONS:
            text = vpn.as_text(vpn.DEFAULTS[const]) or example
            values, problems = vpn.read_config(f"{name} = {text}")
            self.assertEqual((list(values), problems), ([const], []))

    def test_changing_one_line_keeps_the_rest(self):
        mine = "# my notes\nfocus_guard = no\n\n#proxy = http://x\nwatch_interval = 20\n"
        text = vpn.config_with(mine, "watch_interval", "30")
        self.assertEqual(text, mine.replace("20", "30"))
        self.assertEqual(vpn.config_with(mine, "proxy", "http://p:1"), mine.replace("#proxy = http://x", "proxy = http://p:1"))
        self.assertEqual(vpn.read_config(vpn.config_with(mine, "focus_guard", ""))[0], {"WATCH_INTERVAL": 20})
        self.assertIn("ivanti_ui = classic\n", vpn.config_with("", "ivanti_ui", "classic"))

    def screen(self, *keys, before=""):
        """vpn config with these keys -> (settings afterwards, everything that was drawn)."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "config.txt")
            if before:
                os.makedirs(os.path.dirname(path))
                with open(path, "w", encoding="utf-8") as f:
                    f.write(before)
            todo, drawn = list(keys) + ["esc"], []
            with mock.patch.multiple(vpn, CONFIG_FILE=path, msvcrt=object(), VT=True, read_key=lambda: todo.pop(0),
                                     out=lambda text="", end="": drawn.append(text), own_window=lambda: False,
                                     cols=lambda: 100):
                vpn.mode_config()
                self.assertEqual(todo, [])
                self.assertEqual(os.path.exists(path), bool(before) or "enter" in keys or "d" in keys)
                return vpn.read_config()[0], vpn.ANSI_RE.sub("", "".join(drawn))

    def test_the_screen(self):
        names = [o[0] for o in vpn.OPTIONS]
        go = lambda name: ["down"] * names.index(name)
        self.assertEqual(self.screen()[0], {})                              # only looking: no file
        self.assertEqual(self.screen(*go("focus_guard"), "enter")[0], {"FOCUS_GUARD": False})
        self.assertEqual(self.screen("down", "enter", "\x08", "\x08", "3", "0", "enter")[0], {"WATCH_INTERVAL": 30})
        self.assertEqual(self.screen("enter", *"203.0.113.0/24, 198.51.100.7", "enter")[0],
                         {"KEEP_ON_VPN": ["203.0.113.0/24", "198.51.100.7/32"]})
        self.assertEqual(self.screen("down", "d", before="watch_interval = 30")[0], {})
        self.assertEqual(self.screen("down", "enter", "9", "esc", before="watch_interval = 30")[0], {"WATCH_INTERVAL": 30})

    def test_the_screen_refuses_mistakes(self):
        values, drawn = self.screen("down", "enter", "0", "0", "enter", "esc", before="watch_interval = 30")
        self.assertEqual(values, {"WATCH_INTERVAL": 30})
        self.assertIn("needs a whole number from 5 to 300", drawn)
        values, drawn = self.screen("enter", *"203.0.113.0/24, nonsense", "enter", "esc", before="watch_interval = 30")
        self.assertEqual(values, {"WATCH_INTERVAL": 30})
        self.assertIn("entry 2 isn't a network", drawn)

    def test_reaches_the_routes(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.txt")
            with open(path, "w", encoding="utf-8-sig") as f:              # Notepad may add a BOM
                f.write("keep_on_vpn = 203.0.113.0/24\n")
            with mock.patch.object(vpn, "CONFIG_FILE", path):
                try:
                    vpn.apply_config()
                    inside = [n for n in vpn.wanted_routes() if ipaddress.ip_address("203.0.113.9") in n]
                    self.assertEqual(inside, [])
                    self.assertTrue(any(ipaddress.ip_address("203.0.114.9") in n for n in vpn.wanted_routes()))
                    self.assertEqual(vpn.config_summary(), "keep_on_vpn = (1 networks)")
                finally:
                    os.remove(path)
                    vpn.apply_config()
        self.assertTrue(any(ipaddress.ip_address("203.0.113.9") in n for n in vpn.wanted_routes()))


class ClickTest(unittest.TestCase):
    """Reading the session time must never take the keyboard from somebody who is writing."""

    def test_not_during_a_short_pause(self):
        ctl = types.SimpleNamespace(rect=(0, 0, 10, 10), center_y=lambda: 5)
        for idle in (0, 2, 29):
            with mock.patch.multiple(vpn, _READING={"on": True, "clicked": False}, idle_seconds=lambda: idle), \
                    mock.patch.object(vpn.ctypes, "windll", create=True) as win, self.assertRaises(vpn.Busy):
                vpn._click_if_visible(ctl, 1)
            self.assertEqual(win.mock_calls, [])                  # nothing touched at all

    def test_the_keyboard_goes_back(self):
        ctl = types.SimpleNamespace(rect=(0, 0, 10, 10), center_y=lambda: 5)
        for on_top in (True, False):
            with mock.patch.multiple(vpn, _READING={"on": True, "clicked": False}, idle_seconds=lambda: 99), \
                    mock.patch.object(vpn.time, "sleep"), mock.patch.object(vpn.ctypes, "windll", create=True) as win:
                u = win.user32
                u.GetForegroundWindow.return_value = 7            # your editor
                u.GetAncestor.side_effect = [1] if on_top else [7, 1]
                vpn._click_if_visible(ctl, 1)
            u.SetForegroundWindow.assert_called_once_with(7)


class ClockTest(unittest.TestCase):
    def off(self, *answers):
        """The measured clock error when the servers say these offsets (None = no answer)."""
        check, todo = vpn.ClockCheck(), dict(zip(vpn.ClockCheck.HOSTS, answers))

        def ask(host):
            if todo[host] is None:
                raise OSError
            return todo[host]
        check.ask = ask
        check.start()
        return check.result()

    def test_two_servers_have_to_agree(self):
        self.assertAlmostEqual(self.off(74.2, 74.9, None), 74.55)
        self.assertAlmostEqual(self.off(0.3, 900, 0.1), 0.2)      # one is wrong
        self.assertIsNone(self.off(74, None, None))
        self.assertIsNone(self.off(0, 300, 900))

    def test_no_code_with_a_wrong_clock(self):
        class TOTP:
            interval = 30
            now = staticmethod(lambda: "111111")
            def __init__(self, secret): pass
        for off, sent in ((74, False), (-3600, False), (20, True), (None, True)):
            stats = {"tokens_sent": 0}
            with mock.patch.multiple(vpn, CLOCK=types.SimpleNamespace(result=lambda: off), STATS=stats, TOTP_MIN_LEFT=0,
                                     load_settings=dict, save_settings=lambda **k: None), \
                    mock.patch.dict(sys.modules, pyotp=types.SimpleNamespace(TOTP=TOTP)):
                if sent:
                    self.assertEqual(vpn.fresh_code("S", "", FakeStep()), "111111")
                else:
                    with self.assertRaisesRegex(vpn.StepFailed, "clock is .* (ahead|behind)"):
                        vpn.fresh_code("S", "", FakeStep())
                    self.assertNotIn("last_code", stats)


class ScreenTest(unittest.TestCase):
    def dark(self, external=False, idle=999, **signals):
        with mock.patch.multiple(vpn, _DISPLAY={"signals": {k.replace("_", " "): v for k, v in signals.items()}},
                                 idle_seconds=lambda: idle, external_monitor=lambda: external):
            return vpn.screen_dark()

    def test_when_the_screen_counts_as_off(self):
        self.assertFalse(self.dark())                                      # nothing known: try
        self.assertFalse(self.dark(console_display=1, lid=1))
        self.assertFalse(self.dark(console_display=2))                     # only dimmed
        self.assertTrue(self.dark(console_display=0))
        self.assertTrue(self.dark(console_display=1, monitor_power=0))     # one is enough
        self.assertTrue(self.dark(console_display=1, lid=0))               # lid closed, nothing else says so
        self.assertFalse(self.dark(console_display=1, lid=0, external=True))      # working on a big screen
        self.assertFalse(self.dark(console_display=0, lid=0, idle=1))      # you're using it: don't block

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_asking_windows(self):
        self.assertIsInstance(vpn.external_monitor(), bool)
        vpn.start_display_watch()
        time.sleep(1)
        self.assertLessEqual(set(vpn._DISPLAY["signals"]), set(vpn.POWER_SIGNALS))


class MoveFileTest(unittest.TestCase):
    """31 Dec: a virus scanner had the new file open -> 'Access is denied'."""

    def test_tries_again(self):
        real, tries = os.replace, []

        def busy(a, b):
            tries.append(a)
            if len(tries) < 4:
                raise PermissionError(5, "Access is denied")
            real(a, b)
        with tempfile.TemporaryDirectory() as d, mock.patch("os.replace", busy):
            a, b = os.path.join(d, "a"), os.path.join(d, "b")
            open(a, "w").close()
            vpn.move_file(a, b)
            self.assertEqual((os.listdir(d), len(tries)), (["b"], 4))
            with mock.patch("os.replace", side_effect=PermissionError):
                self.assertRaises(PermissionError, vpn.move_file, b, a, 0.2)       # but not forever
            self.assertRaises(FileNotFoundError, lambda: [vpn.move_file(a, b) for _ in range(9)])

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_a_file_that_is_really_open(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a"), os.path.join(d, "b")
            for path in (a, b):
                open(path, "w").close()
            for held in (a, b):
                open(a, "w").close()
                f = open(held)
                self.assertRaises(PermissionError, os.replace, a, b)
                threading.Timer(0.5, f.close).start()
                vpn.move_file(a, b)
                self.assertEqual(os.listdir(d), ["b"])


class SettingsTest(unittest.TestCase):
    def test_saved_in_one_go(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(vpn, "SETTINGS_FILE", os.path.join(d, "sub", "s.json")):
            vpn.save_settings(a=1)
            vpn.save_settings(b=2)
            self.assertEqual(vpn.load_settings(), {"a": 1, "b": 2})
            self.assertEqual(os.listdir(os.path.join(d, "sub")), ["s.json"])


class RouteTest(unittest.TestCase):
    def test_private_ranges_stay_on_the_vpn(self):
        routes = list(vpn.wanted_routes())
        for ip in ("10.16.205.90", "172.16.0.1", "192.168.1.1", "100.64.0.1", "169.254.1.1"):
            self.assertFalse(any(ipaddress.ip_address(ip) in n for n in routes), ip)
        for ip in ("8.8.8.8", "1.1.1.1", "142.250.1.1", "172.32.0.1"):
            self.assertTrue(any(ipaddress.ip_address(ip) in n for n in routes), ip)


class VersionTest(unittest.TestCase):
    def test_order(self):
        v = ["20261211", "20261212", "20261212.2", "20261212.9", "20261212.10", "20261213"]
        self.assertEqual(sorted(reversed(v), key=vpn.ver_key), v)

    def test_changelog_starts_with_this_version(self):
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
            first = re.search(r"^## \[([\d.]+)\]", f.read(), re.M).group(1)
        self.assertEqual(first, vpn.TOOL_VERSION)

    def test_rolled_back_version_is_not_suggested_again(self):
        with mock.patch.object(vpn, "TOOL_VERSION", "20261201"):
            self.assertTrue(vpn.update_wanted("20261202", {}))
            self.assertFalse(vpn.update_wanted("20261202", {"skip_update": "20261202"}))
            self.assertTrue(vpn.update_wanted("20261203", {"skip_update": "20261202"}))
            self.assertFalse(vpn.update_wanted("20261130", {}))


class RollbackTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.cur = os.path.join(d.name, "vpn.py")
        self.write(self.cur, f'TOOL_VERSION = "{vpn.TOOL_VERSION}"\n')
        self.saved = {}

    @staticmethod
    def write(path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def rollback(self):
        with mock.patch.multiple(vpn, FROZEN=False, DASH=None, out=lambda *a, **k: None, Step=mock.MagicMock(),
                                 save_settings=self.saved.update, running_installed=lambda: False), \
                mock.patch.object(sys, "argv", [self.cur]):
            vpn.mode_rollback()

    def test_swaps_the_two_versions(self):
        self.write(self.cur + ".bak", 'TOOL_VERSION = "20261201"\n')
        self.rollback()
        self.assertEqual(vpn.script_version(self.cur), "20261201")
        self.assertEqual(vpn.script_version(self.cur + ".bak"), vpn.TOOL_VERSION)
        self.assertEqual(self.saved["skip_update"], vpn.TOOL_VERSION)

    def test_damaged_backup_changes_nothing(self):
        self.write(self.cur + ".bak", 'TOOL_VERSION = "20261201"\ndef broken(:\n')
        self.rollback()
        self.assertEqual(vpn.script_version(self.cur), vpn.TOOL_VERSION)
        self.assertEqual(self.saved, {})

    def test_no_backup(self):
        self.rollback()
        self.assertEqual(vpn.script_version(self.cur), vpn.TOOL_VERSION)


class UpdateTest(unittest.TestCase):
    def check(self, version, assets=("vpn.py", "vpn.exe"), settings=None):
        info = {"tag_name": f"v{version}", "assets": [{"name": n} for n in assets]}
        log = f"## [{version}] - x\n- **First** thing that changed. More about it\n- Second\n\n## [{vpn.TOOL_VERSION}] - x\n- old\n"
        get = lambda url, timeout=0: (vpn.json.dumps(info) if "api.github" in url else log).encode()
        with mock.patch.multiple(vpn, _http_get=get, load_settings=lambda: settings or {},
                                 save_settings=lambda **kw: None):
            up = vpn.Updates()
            up.next = time.time() + 9999
            up.check()
        return up

    def test_what_is_offered(self):
        up = self.check("20990101")
        self.assertEqual((up.ver, up.notes), ("20990101", ["First thing that changed", "Second"]))
        self.assertIsNone(self.check(vpn.TOOL_VERSION).ver)
        self.assertIsNone(self.check("20200101").ver)
        self.assertIsNone(self.check("20990101", settings={"skip_update": "20990101"}).ver)
        up = self.check("20990101", assets=())                     # published, but vpn.exe isn't built yet
        self.assertIsNone(up.ver)
        self.assertLess(up.next, time.time() + 1801)               # looks again soon

    def test_test_versions_only_for_those_who_want_them(self):
        release = lambda v, pre, draft=False: {"tag_name": v, "prerelease": pre, "draft": draft, "assets": []}
        every = [release("v20990103", True, draft=True), release("v20990102.2", True), release("v20990102.10", True),
                 release("nightly", True), release("v20990101", False)]
        get = lambda url, timeout=0: vpn.json.dumps(every[-1] if url.endswith("/latest") else every).encode()
        with mock.patch.object(vpn, "_http_get", get):
            self.assertEqual(vpn.remote_version()[0], "20990101")
            with mock.patch.object(vpn, "TEST_VERSIONS", True):
                self.assertEqual(vpn.remote_version()[0], "20990102.10")
        self.assertIs(vpn.DEFAULTS["TEST_VERSIONS"], False)

    def test_checks_again_while_watching(self):
        clock, checks = Clock(), []
        up = vpn.Updates()
        now = types.SimpleNamespace(Thread=lambda target, daemon: types.SimpleNamespace(
            start=lambda: (checks.append(clock.now), setattr(up, "busy", False))))
        with mock.patch.multiple(vpn, time=clock, threading=now):
            for _ in range(9 * 60):
                up.tick()
                clock.sleep(60)
        self.assertEqual([round((c - checks[0]) / 3600) for c in checks], [0, 4, 8])

    # ---- the restart, with real processes
    HEAD = """
import json, os, sys
here = os.path.dirname(os.path.abspath(sys.argv[0])); info = os.path.join(here, "restart.json")
def say(x): open(os.path.join(here, "said"), "a").write(x + "\\n")
def running(): d = json.load(open(info)); os.remove(info); return d
assert os.environ["VPNTOOL_CHILD"] == "1" and sys.argv[1:] == ["watch"]
"""

    def restart(self, new, old="say('old ' + str(running().get('failed')))"):
        with tempfile.TemporaryDirectory() as d:
            script, settings = os.path.join(d, "vpn.py"), {}
            for path, code in ((script, new), (script + ".bak", old)):
                with open(path, "w") as f:
                    f.write(self.HEAD + code)
            with mock.patch.multiple(vpn, RESTART_FILE=os.path.join(d, "restart.json"), clean_env=lambda: dict(os.environ),
                                     save_settings=lambda **kw: settings.update(kw), running_installed=lambda: True), \
                    mock.patch.object(sys, "argv", [script]), mock.patch("signal.signal"):
                vpn.write_restart({"from": "1", "to": "2"})
                code = vpn.run_new_version()
                self.assertFalse(os.path.exists(vpn.RESTART_FILE))
            with open(os.path.join(d, "said")) as f:
                return code, f.read().split("\n")[:-1], settings

    def test_restart(self):
        self.assertEqual(self.restart("say('new from ' + running()['from'])"), (0, ["new from 1"], {}))

    def test_updating_twice_in_the_same_window(self):
        code, said, _ = self.restart("""
again = os.path.join(here, "again")
say(running()["from"])
if not os.path.exists(again):
    open(again, "w").close(); json.dump({"from": "2"}, open(info, "w")); sys.exit(75)
""")
        self.assertEqual((code, said), (0, ["1", "2"]))

    def test_a_version_that_does_not_start_is_taken_back(self):
        code, said, settings = self.restart("sys.stderr = None; say('new'); import no_such_module")
        self.assertEqual((code, said), (0, ["new", "old 2"]))
        self.assertEqual((settings["skip_update"], settings["installed_version"]), ("2", "1"))
        code, said, _ = self.restart("say('new'); sys.exit(1)", old="say('old'); sys.exit(1)")
        self.assertEqual((code, said), (1, ["new", "old"]))        # both broken: no endless loop

    def test_an_error_later_on_is_no_reason_to_go_back(self):
        code, said, _ = self.restart("running(); say('new'); sys.exit(1)")
        self.assertEqual((code, said), (1, ["new"]))

    def test_install(self):
        with tempfile.TemporaryDirectory() as d:
            script = os.path.join(d, "vpn.py")
            with open(script, "wb") as f:
                f.write(b"old")
            good = b'TOOL_VERSION = "20990101"\n'
            for raw, ok in ((good, True), (good + b"def (", False), (b"<html>", False)):
                with open(script, "wb") as f:
                    f.write(b"old")
                get = lambda url, timeout=0: b'{"tag_name": "v20990101"}' if "api.github" in url else raw
                with mock.patch.multiple(vpn, _http_get=get, save_settings=lambda **kw: None,
                                         running_installed=lambda: False), mock.patch.object(sys, "argv", [script]):
                    if ok:
                        vpn.install_update("20990101", lambda t: None)
                    else:
                        self.assertRaises(Exception, vpn.install_update, "20990101", lambda t: None)
                with open(script, "rb") as f:
                    self.assertEqual(f.read(), good if ok else b"old")

    def test_a_busy_old_file_is_moved_away(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.path.join(d, "vpn-core.exe.old")
            open(old, "w").close()
            with mock.patch("os.remove", side_effect=PermissionError):
                vpn.make_room(old)
            self.assertEqual(len(os.listdir(d)), 1)
            self.assertFalse(os.path.exists(old))


class LauncherTest(unittest.TestCase):
    """The small vpn.exe behind Win+R is kept up to date by vpn.py itself."""
    NEW = b"MZ" + b"n" * 30_000

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home, self.winr = os.path.join(d.name, "home"), os.path.join(d.name, "winr")
        for path, text in ((self.home, "launch.txt"), (self.winr, "vpn.exe"), (self.winr, "vpnoff.exe")):
            os.makedirs(path, exist_ok=True)
            with open(os.path.join(path, text), "wb") as f:
                f.write(b"old")
        self.settings, self.asked = {}, []
        patch = mock.patch.multiple(
            vpn, tool_home=lambda: self.home, winr_dir=lambda: self.winr, running_installed=lambda: True,
            load_settings=lambda: self.settings, save_settings=lambda **kw: self.settings.update(kw),
            _http_get=self.get)
        patch.start()
        self.addCleanup(patch.stop)
        self.answer = self.NEW

    def get(self, url, timeout=0):
        self.asked.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def files(self):
        out = {}
        for name in sorted(os.listdir(self.winr)):
            with open(os.path.join(self.winr, name), "rb") as f:
                out[name] = f.read()
        return out

    def test_fetched_once_from_this_version(self):
        self.assertTrue(vpn.launcher_outdated())
        vpn.update_launcher()
        self.assertEqual(self.files(), {"vpn.exe": self.NEW, "vpnoff.exe": self.NEW})
        self.assertFalse(vpn.launcher_outdated())
        self.assertEqual(self.asked, [f"https://github.com/{vpn.UPDATE_REPO}/releases/download/"
                                      f"v{vpn.TOOL_VERSION}/vpnlauncher.exe"])

    def test_a_bad_download_changes_nothing(self):
        for answer in (b"<html>blocked</html>" * 1000, b"MZ", OSError("offline")):
            self.answer = answer
            step = types.SimpleNamespace(update=lambda t: None, note=lambda *a: self.asked.append(a[0]))
            vpn.finish_launcher(step)
            self.assertIn("trying again", self.asked[-1])
            self.assertEqual(self.files(), {"vpn.exe": b"old", "vpnoff.exe": b"old"})
            self.assertTrue(vpn.launcher_outdated())

    def test_only_the_installed_copy_does_it(self):
        with mock.patch.object(vpn, "running_installed", lambda: False):
            self.assertFalse(vpn.launcher_outdated())
        os.remove(os.path.join(self.home, "launch.txt"))                    # set up with vpn.cmd: no launcher
        self.assertFalse(vpn.launcher_outdated())

    def test_rollback_to_an_exe_that_needs_admin(self):
        vpn.update_launcher()
        vpn.allow_plain_start(False)
        self.assertTrue(vpn.launcher_outdated())                            # put right by the next newer version

    def test_launcher_source_matches(self):
        with open(os.path.join(ROOT, "launcher", "vpnlauncher.c"), encoding="utf-8") as f:
            c = f.read()
        self.assertIn(f'#define PLAIN_OK L"{vpn.PLAIN_OK}"', c)
        words = lambda name: set(re.findall(r'L"([^"]+)"', re.search(name + r"\[\] = \{(.*?)\}", c).group(1)))
        self.assertEqual(words("ADMIN") - {"app", "terminal"}, {"connect", "watch", "routes", "report", "inspect"})
        self.assertEqual(words("OFF"), {w.lstrip("/") for w in vpn.DELETE_FLAGS})


class ReportTest(unittest.TestCase):
    PRIVATE = ["Office-HQ", "Lab", "vpn.corp.example", "jdoe", "LAPTOP-77", "CORPDOM", "123 456", "987654",
               "203.0.113.7", "10.16.205.90", "john.doe@corp.example", "other.corp.example"]

    def report(self):
        redact = vpn.Redactor(["Office-HQ", "Lab"], ["vpn.corp.example"], user="jdoe", machine="LAPTOP-77",
                              domain="CORPDOM", home=r"C:\Users\jdoe")
        log = ["12:00:00  pressed Connect on Office-HQ", "12:00:01  sent token 123 456",
               "12:00:02  sent token 987654 (retry 2)", "12:00:03  ended the old session (203.0.113.7)",
               r"12:00:04  C:\Users\jdoe\AppData\Local\VPNTool\vpn.py", "12:00:05  CORPDOM\\jdoe on LAPTOP-77",
               "12:00:06  john.doe@corp.example", "12:00:07  via Wi-Fi · 192.168.1.1 · 8.8.8.8",
               "12:00:08  Label Collaboration", "12:00:09  tool v20261229.7 · Ivanti 22.8.6.44527"]
        windows = [("Connect to: Lab  process=Pulse.exe",
                    ["Group      'Connection Name Office-HQ'  id= class=x", "Text       'https://vpn.corp.example/support'",
                     "Text       'https://other.corp.example/x'", "Text       '10.16.205.90'"])]
        return vpn.build_report(windows, [("tool", "v1"), ("settings", "{}")], log, redact)

    def test_nothing_private_is_left(self):
        text = "\n".join(self.report().values())
        for word in self.PRIVATE:
            self.assertNotRegex(text, r"(?i)(?<![A-Za-z0-9])" + re.escape(word) + r"(?![A-Za-z0-9])")

    def test_stays_useful(self):
        text = "\n".join(self.report().values())
        for word in ("pressed Connect on <connection-1>", "<connection-2>", "192.168.1.1", "8.8.8.8",
                     "Label Collaboration", "22.8.6.44527", "sent token <code>"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
