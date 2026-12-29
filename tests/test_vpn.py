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
import sys
import tempfile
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
        return "12:00:00"


class FakeIvanti:
    """script = [(page, {control name: next page number})]; 'after' = move on by itself."""

    def __init__(self, script, clock):
        self.script, self.clock, self.k = script, clock, 0
        self.pressed, self.codes, self.since, self.restarts = [], [], clock.now, 0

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
        patches = dict(time=clock, snapshot=iv.snapshot, press=iv.press, tunnel_adapter=iv.adapter,
                       nx_fill_token=iv.fill, start_pulse=iv.restart, find_newux_hwnd=lambda: 1,
                       esc_pressed=lambda: False, fresh_code=lambda *a: next(codes),
                       screen_unavailable=lambda: "", STATS={"tokens_sent": 0}, WATCHING=False, GUARD=None)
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
