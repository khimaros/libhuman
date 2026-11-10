"""end-to-end tests: a real capture session, driven in headless chromium.

input devices are fifos fed synthetic evdev records, because injecting real events would land on
the desktop of whoever runs the tests.
"""

import json
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from collections import Counter
from itertools import pairwise
from pathlib import Path

from playwright.sync_api import sync_playwright

import human
from capture.recorder import find_devices
from capture.session import DEVICE_PATTERN
from libhuman.autoplay import find_chromium
from libhuman.drive import WHEEL_DELTA, App, HumanApp, as_plan, chord_keys
from libhuman.solvers import DRILL_ACTIONS, SOLVERS
from libhuman.trained import HEURISTIC, from_export, load_model
from training.counts import count_moves, curve_samples, gain_curve
from training.dataset import examples, key_runs, load
from training.needs import MAX_MIX_TRIALS, NEEDS, plan_mix
from training.segments import Timeline, chord_rows, entry_rows, mistake_kind, mistake_rows, pause_rows, segments
from training.shapes import hand_tuned, jitter, shapes

ROOT = Path(__file__).resolve().parent.parent
CHAINS = {
    "order", "research", "invoice", "triage", "deploy", "codefix",
    "tidy", "compare", "sheet", "scroll", "sort", "transcribe",
}  # fmt: skip
DRILLS = {
    "drill-click": 40, "drill-double": 25, "drill-buttons": 20, "drill-drag": 25,
    "drill-scroll": 10, "drill-modclick": 20, "drill-keys": 20, "drill-type": 8, "drill-form": 15, "drill-edit": 12,
    "drill-hold": 12, "drill-wait": 8, "drill-read": 10, "drill-mix": 225,
}  # fmt: skip
# drills whose trials last seconds of real time, so the tests play only a few
SLOW_DRILLS = ("drill-hold", "drill-wait", "drill-mix")
SHORT_TRIALS = 2
MIN_WAIT_MS, MAX_WAIT_MS = 8000, 20000
MIN_SENTENCES, MAX_SENTENCES = 1, 8
SENTENCE_COUNT = 12
CONTEXT_MENU = """(selector) => {
  const event = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
  document.querySelector(selector).dispatchEvent(event);
  return event.defaultPrevented;
}"""
# the core's limits in counts: a stroke's mean speed per ms, and the longest stroke that may end a reach
MAX_MEAN_SPEED = 9.0
MAX_LAST_STROKE = 2600
# a wait longer than this between reports is a pause between strokes
STILL_MS = 20
DESKTOP_GAIN = 0.25
HAND_TUNED = {"backend": HEURISTIC}
IDLE_WAIT_MS = 100
MIX_TRIALS = 30
BEHAVIORS = {
    "plan", "clicks", "doubles", "drags", "scroll", "pauses", "mistakes", "reports", "spatial", "holds", "fidgets",
    "reading", "read_paths", "chords", "modifier_clicks",
}  # fmt: skip
# a nudge out and back of a resting hand, and a move as large as underlining a word while reading
FIDGET_PX, UNDERLINE_PX = 6, 300
STILL_REST_S = 3.0
STILL_SLACK_MS = 150
APP_NAMES = r"Browser|Terminal|Files|Notes|Code|Sheet|Settings|Chat"
CHROME_ARGS = ["--auto-accept-this-tab-capture", "--auto-select-tab-capture-source-by-title=libhuman"]
VIEWPORT = {"width": 1920, "height": 1080}
# a browser that exits at once while a helper keeps writing into its profile for a second, as
# chrome's helpers can outlive it
LINGERING_BROWSER = f"""#!{sys.executable}
import os, subprocess, sys, time
profile = next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--user-data-dir="))
open(sys.argv[0] + ".profile", "w").write(profile)
writer = '''import os, sys, time
end = time.time() + 1.0
while time.time() < end:
    os.makedirs(sys.argv[1] + "/Default", exist_ok=True)
    open(sys.argv[1] + "/Default/%f" % time.time(), "w").close()
'''
subprocess.Popen([sys.executable, "-c", writer, profile], start_new_session=True)
while not os.path.isdir(profile + "/Default"):
    time.sleep(0.01)
"""
EVENT = struct.Struct("qqHHi")
EV_SYN, EV_KEY, EV_REL = 0, 1, 2
REL_X = 0
KEY_A, BTN_LEFT = 30, 0x110
GATE_SETTLE_S = 0.4
DEADLINE_S = 15
SEED = 7
CURSOR_BOX = (16, 22)
# below the 500 ms delay before a host starts repeating a held key
MAX_KEY_HOLD_MS = 300
# a test releases this long after the cue, because one released before it starts over
HOLD_LATE_MS = 150
HOLD_PLAY_S = 300
# a test session's mouse sends one count per two pixels, on a clock this far ahead
RAW_GAIN = 0.5
RAW_OFFSET_MS = 5000.0


def wait_for(check, message, seconds=DEADLINE_S):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError(f"timed out: {message}")


class Session:
    """one capture session process with fifo input devices and a headless page."""

    def __init__(
        self, playwright, chains="", seed=SEED, interrupt=0, raw=False, data_dir=None, video=False, trials=0, mix="",
        browser=None, env=None,
    ):  # fmt: skip
        self.dir = tempfile.TemporaryDirectory()
        base = Path(self.dir.name)
        self.data = data_dir or base / "data"
        command = [
            sys.executable, "-m", "capture.session", *(["--browser", browser] if browser else ["--no-browser"]),
            "--data-dir", str(self.data), "--seed", str(seed), "--interrupt-delay", str(interrupt),
            "--trials", str(trials),
        ]  # fmt: skip
        if chains:
            command += ["--chains", chains]
        if video:
            command += ["--video"]
        if mix:
            command += ["--mix", mix]
        self.fifo = base / "device"
        if raw:
            os.mkfifo(self.fifo)
            command += ["--input-device", str(self.fifo)]
        else:
            command += ["--no-raw"]
        self.process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, env=env)
        self.url = self._read_url()
        self.writer = os.open(self.fifo, os.O_WRONLY) if raw else None
        self.browser = playwright.chromium.launch(
            headless=True, executable_path=find_chromium(playwright), args=CHROME_ARGS
        )
        self.page = self.browser.new_page(viewport=VIEWPORT)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def _read_url(self):
        for line in self.process.stdout:
            if found := re.search(r"url: (\S+)", line):
                return found.group(1)
        raise AssertionError("session printed no url")

    def begin(self):
        self.page.goto(self.url)
        self.page.click("[data-target=begin]")
        self.start_chain()

    def start_chain(self):
        self.page.click("[data-target='brief:start']")
        wait_for(lambda: self.page.locator("#checklist").count(), "chain start")

    def feed(self, event_type, code, value):
        now = time.clock_gettime(time.CLOCK_MONOTONIC)
        sec, usec = int(now), int((now - int(now)) * 1e6)
        records = EVENT.pack(sec, usec, event_type, code, value) + EVENT.pack(sec, usec, EV_SYN, 0, 0)
        os.write(self.writer, records)

    def finish(self):
        self.page.keyboard.press("Control+Alt+q")
        return self.wait_done()

    def wait_done(self):
        wait_for(lambda: self.process.poll() is not None, "session exit")
        return max(self.data.glob("*/session.json")).parent

    def close(self):
        self.browser.close()
        self.process.kill()
        if self.writer is not None:
            os.close(self.writer)
        self.dir.cleanup()


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()

    @classmethod
    def tearDownClass(cls):
        cls.playwright.stop()

    def session(self, **options):
        session = Session(self.playwright, **options)
        self.addCleanup(session.close)
        return session


def input_rows(path):
    return [line.split(",") for line in (path / "input.csv").read_text().splitlines()[1:]]


def ui_events(path):
    return [json.loads(line) for line in (path / "ui.jsonl").read_text().splitlines()]


class CaptureTest(Base):
    def test_a_browser_whose_helpers_outlive_it_still_leaves_a_saved_session(self):
        browser = Path(tempfile.mkdtemp()) / "browser"
        self.addCleanup(shutil.rmtree, browser.parent, True)
        browser.write_text(LINGERING_BROWSER, encoding="utf-8")
        browser.chmod(0o755)
        session = self.session(browser=str(browser))
        path = session.wait_done()
        self.assertEqual(session.process.returncode, 0)
        self.assertTrue((path / "session.json").exists())
        profile = Path(browser.with_suffix(".profile").read_text(encoding="utf-8"))
        self.assertFalse(profile.exists(), "the browser profile is removed once its helpers stop")

    def test_a_session_without_a_browser_makes_no_browser_profile(self):
        before = set(Path(tempfile.gettempdir()).glob("libhuman-chrome-*"))
        self.session()
        self.assertEqual(set(Path(tempfile.gettempdir()).glob("libhuman-chrome-*")) - before, set())

    def test_session_finishes_cleanly_without_gsettings(self):
        env = {**os.environ, "PATH": ""}
        session = self.session(env=env)
        session.begin()
        path = session.finish()
        self.assertEqual(session.process.returncode, 0)
        meta = json.loads((path / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["desktop"], {})

    def test_raw_device_discovery_picks_mice_and_keyboards_by_default(self):
        self.assertEqual(DEVICE_PATTERN, "")
        sample = (
            'N: Name="USB Optical Mouse"\nH: Handlers=mouse0 event2\nB: REL=1943\n\n'
            'N: Name="Generic Keyboard"\nH: Handlers=sysrq kbd leds event3\nB: KEY=10000 7fffffff\n\n'
            'N: Name="Power Button"\nH: Handlers=kbd event0\nB: KEY=10000000000000 0\n\n'
            'N: Name="HDA Jack"\nH: Handlers=event4\nB: SW=14'
        )
        with tempfile.TemporaryDirectory() as directory:
            table = Path(directory) / "devices"
            table.write_text(sample, encoding="utf-8")
            found = find_devices(DEVICE_PATTERN, devices_path=table)
            filtered = find_devices("Optical", devices_path=table)
        self.assertEqual(
            found,
            {
                "USB Optical Mouse (event2)": Path("/dev/input/event2"),
                "Generic Keyboard (event3)": Path("/dev/input/event3"),
            },
        )
        self.assertEqual(filtered, {"USB Optical Mouse (event2)": Path("/dev/input/event2")})

    def test_find_chromium_resolves_without_hardcoded_revision(self):
        resolved = find_chromium(self.playwright)
        self.assertTrue(resolved.exists())
        previous = os.environ.get("LIBHUMAN_CHROME")
        os.environ["LIBHUMAN_CHROME"] = str(resolved)
        try:
            self.assertEqual(find_chromium(self.playwright), resolved)
        finally:
            if previous is None:
                os.environ.pop("LIBHUMAN_CHROME", None)
            else:
                os.environ["LIBHUMAN_CHROME"] = previous

    def test_token_is_required(self):
        session = self.session()
        host = re.match(r"(http://[^/]+)", session.url).group(1)
        request = urllib.request.Request(f"{host}/ui", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request)
        self.assertEqual(caught.exception.code, 403)

    def test_a_session_without_raw_reads_no_input_devices(self):
        session = self.session()
        session.begin()
        session.page.mouse.move(300, 300)
        session.page.mouse.click(400, 400)
        session.page.keyboard.press("a")
        time.sleep(GATE_SETTLE_S)
        path = session.finish()
        self.assertFalse((path / "input.csv").exists())
        meta = json.loads((path / "session.json").read_text())
        self.assertFalse(meta["raw"])
        self.assertNotIn("devices", meta)
        kinds = {event["kind"] for event in ui_events(path)}
        self.assertLessEqual({"move", "press", "release", "keydown", "keyup"}, kinds)

    def test_sessions_alternate_groups_and_ignore_other_folders(self):
        with tempfile.TemporaryDirectory() as data:
            (Path(data) / "demo").mkdir()
            abandoned = self.session(data_dir=Path(data))
            abandoned.page.goto(abandoned.url)
            time.sleep(GATE_SETTLE_S)
            abandoned.process.terminate()
            abandoned.wait_done()
            time.sleep(1.1)
            chains = []
            for _ in range(2):
                session = self.session(data_dir=Path(data))
                session.begin()
                meta = json.loads((session.finish() / "session.json").read_text())
                chains.append((meta["session_number"], meta["chains"][0]))
                time.sleep(1.1)
        self.assertEqual(chains, [(0, "order"), (1, "research")])

    def test_input_is_kept_only_while_focused(self):
        session = self.session(raw=True)
        session.begin()
        time.sleep(GATE_SETTLE_S)
        session.feed(EV_REL, REL_X, 11)
        time.sleep(GATE_SETTLE_S)
        session.page.evaluate("window.dispatchEvent(new Event('blur'))")
        time.sleep(GATE_SETTLE_S)
        session.feed(EV_REL, REL_X, 22)
        session.feed(EV_KEY, KEY_A, 1)
        time.sleep(GATE_SETTLE_S)
        session.page.evaluate("window.dispatchEvent(new Event('focus'))")
        time.sleep(GATE_SETTLE_S)
        session.feed(EV_REL, REL_X, 33)
        time.sleep(GATE_SETTLE_S)
        values = [row[4] for row in input_rows(session.finish()) if row[1] != "gate" and row[2] == str(EV_REL)]
        self.assertEqual(values, ["11", "33"])
        self.assertEqual(session.errors, [])

    def test_input_stops_when_the_app_goes_away(self):
        session = self.session(raw=True)
        session.begin()
        time.sleep(GATE_SETTLE_S)
        session.feed(EV_REL, REL_X, 44)
        time.sleep(GATE_SETTLE_S)
        session.page.close()
        time.sleep(1.5)
        session.feed(EV_REL, REL_X, 55)
        time.sleep(GATE_SETTLE_S)
        session.process.terminate()
        values = [row[4] for row in input_rows(session.wait_done()) if row[1] != "gate" and row[2] == str(EV_REL)]
        self.assertEqual(values, ["44"])

    def test_session_output(self):
        session = self.session(raw=True)
        session.begin()
        time.sleep(GATE_SETTLE_S)
        for _ in range(5):
            session.page.mouse.click(500, 500)
            session.feed(EV_KEY, BTN_LEFT, 1)
            session.feed(EV_KEY, BTN_LEFT, 0)
            time.sleep(0.15)
        path = session.finish()
        meta = json.loads((path / "session.json").read_text())
        self.assertEqual(meta["seed"], SEED)
        self.assertTrue(meta["raw"])
        self.assertEqual(meta["dpi"], 800)
        self.assertGreaterEqual(meta["clock"]["matches"], 3)
        events = ui_events(path)
        kinds = {event["kind"] for event in events}
        self.assertLessEqual({"start", "brief", "chain_start", "draw", "element", "press"}, kinds)
        self.assertFalse((path / "video.webm").exists())
        self.assertNotIn("video", kinds)
        draw = next(event for event in events if event["kind"] == "draw" and event["shown"])
        self.assertLessEqual({"id", "x", "y", "w", "h", "visible"}, set(draw["shown"][0]))

    def brief_box(self, session):
        session.page.goto(session.url)
        session.page.click("[data-target=begin]")
        return session.page.locator("#brief").bounding_box()

    def test_brief_is_a_modal_at_a_random_spot(self):
        boxes = [self.brief_box(self.session(seed=seed)) for seed in (1, 2, 3)]
        self.assertGreater(len({(box["x"], box["y"]) for box in boxes}), 1)
        for box in boxes:
            self.assertLess(box["width"], VIEWPORT["width"] / 2)
            self.assertGreaterEqual(box["x"], 0)
            self.assertGreaterEqual(box["y"], 0)
            self.assertLessEqual(box["x"] + box["width"], VIEWPORT["width"])
            self.assertLessEqual(box["y"] + box["height"], VIEWPORT["height"])

    def test_brief_waits_for_a_click_and_the_click_is_recorded(self):
        session = self.session()
        self.brief_box(session)
        time.sleep(1.5)
        self.assertEqual(session.page.locator("#brief").count(), 1)
        self.assertEqual(session.page.locator("#checklist").count(), 0)
        session.start_chain()
        self.assertEqual(session.page.locator("#brief").count(), 0)
        events = ui_events(session.finish())
        press = next(e for e in events if e["kind"] == "press" and e.get("target") == "brief:start")
        self.assertLessEqual({"x", "y", "w", "h"}, set(press["rect"]))
        chain_start = next(e for e in events if e["kind"] == "chain_start")
        self.assertLess(press["t"], chain_start["t"])


NOISE = """() => {
  const canvas = document.createElement('canvas');
  canvas.width = 640; canvas.height = 360;
  canvas.style = 'position:fixed;inset:0;width:100%;height:100%;z-index:9999;pointer-events:none';
  document.body.append(canvas);
  const paint = canvas.getContext('2d');
  setInterval(() => {
    const image = paint.createImageData(640, 360);
    crypto.getRandomValues(image.data.subarray(0, 65536));
    for (let i = 3; i < image.data.length; i += 4) image.data[i] = 255;
    paint.putImageData(image, 0, 0);
  }, 33);
}"""
MIN_NOISY_VIDEO_BYTES = 300_000
# read directly, because playwright treats the bar as hidden while its animation has no width
PAGE_LOADED = "document.querySelector('.progress').hidden"


class DesktopTest(Base):
    def open_shop(self, session):
        session.page.click("[data-target='dock:browser']")
        session.page.click("[data-target='browser:bookmark:Shop']")
        session.page.wait_for_selector("[data-target='link:shop.example/p/p0']")

    def test_ctrl_backspace_deletes_a_word(self):
        session = self.session()
        session.begin()
        session.page.click("[data-target='dock:notes']")
        text = session.page.locator("[data-target='notes:text']")
        text.click()
        session.page.keyboard.type("hello world")
        session.page.keyboard.press("Control+Backspace")
        self.assertEqual(text.input_value(), "hello ")

    def test_middle_click_opens_a_background_tab(self):
        session = self.session()
        session.begin()
        self.open_shop(session)
        session.page.click("[data-target='link:shop.example/p/p0']", button="middle")
        self.assertEqual(session.page.locator(".tab").count(), 2)
        self.assertEqual(session.page.locator("[data-target='browser:address']").input_value(), "shop.example")

    def test_ctrl_click_opens_a_background_tab(self):
        session = self.session()
        session.begin()
        self.open_shop(session)
        session.page.click("[data-target='link:shop.example/p/p0']", modifiers=["Control"])
        self.assertEqual(session.page.locator(".tab").count(), 2)
        session.page.click("[data-target='browser:tab:1']")
        session.page.wait_for_selector("[data-target='shop:add']")

    def test_middle_click_on_a_bookmark_opens_a_background_tab(self):
        session = self.session()
        session.begin()
        self.open_shop(session)
        session.page.click("[data-target='browser:bookmark:Bank']", button="middle")
        self.assertEqual(session.page.locator(".tab").count(), 2)
        self.assertEqual(session.page.locator("[data-target='browser:address']").input_value(), "shop.example")

    def test_switching_tabs_keeps_entered_text(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.go("mail.example/compose")
        app.target("mail:body").fill("half written")
        app.target("browser:tab-new").click()
        app.target("browser:tab:0").click()
        self.assertEqual(app.target("mail:body").input_value(), "half written")
        self.assertEqual(app.target("browser:address").input_value(), "mail.example/compose")

    def test_every_action_records_a_bounding_box(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        dock = app.target("dock:notes").bounding_box()
        app.target("dock:notes").click()
        app.target("notes:text").click()
        session.page.keyboard.press("a")
        session.page.mouse.click(4, 600)
        session.page.mouse.move(600, 400)
        session.page.mouse.wheel(0, 120)
        time.sleep(GATE_SETTLE_S)
        events = ui_events(session.finish())
        press = next(e for e in events if e["kind"] == "press" and e.get("target") == "dock:notes")
        self.assertEqual((press["rect"]["x"], press["rect"]["w"]), (dock["x"], dock["width"]))
        release = next(e for e in events if e["kind"] == "release" and e.get("target") == "dock:notes")
        self.assertIn("rect", release)
        key = next(e for e in events if e["kind"] == "press" and e.get("key") == "a")
        self.assertEqual(key["target"], "notes:text")
        self.assertIn("rect", key)
        wheel = next(e for e in events if e["kind"] == "wheel")
        self.assertIn("rect", wheel)
        empty = next(e for e in events if e["kind"] == "press" and e.get("x") == 4)
        self.assertEqual(empty["area"], "desktop")
        self.assertIn("rect", empty)

    def test_middle_click_closes_a_tab(self):
        session = self.session()
        session.begin()
        self.open_shop(session)
        session.page.click("[data-target='browser:tab-new']")
        session.page.click("[data-target='browser:tab:1']", button="middle")
        self.assertEqual(session.page.locator(".tab").count(), 1)


class Driver(App):
    def __init__(self, session):
        super().__init__(session.page)


class FilesTest(Base):
    HOME = "/home/me"

    def has_file(self, app, path):
        return app.page.evaluate("path => libhuman.world.files.has(path)", path)

    def two_windows(self, session):
        """open two files windows side by side, the second showing Pictures."""
        app = Driver(session)
        app.target("dock:files").click()
        app.target("dock:files").click(button="middle")
        wins = session.page.locator(".window[data-app=files]")
        self.assertEqual(wins.count(), 2)
        session.page.evaluate("libhuman.desktop.windows.forEach((w, i) => w.place(i * 960, 40, 940, 700))")
        return app, wins.nth(0), wins.nth(1)

    def drag(self, page, source, target):
        start, end = source.bounding_box(), target.bounding_box()
        page.mouse.move(start["x"] + 30, start["y"] + 30)
        page.mouse.down()
        page.mouse.move(end["x"] + 30, end["y"] + 30, steps=20)
        page.mouse.up()

    def test_globs_expand_in_the_terminal(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.run("cd ~/Downloads")
        app.run("mv *.jpg ~/Pictures")
        app.run("rm cache?.tmp")
        for name in ("beach", "family", "garden"):
            self.assertTrue(self.has_file(app, f"{self.HOME}/Pictures/{name}.jpg"))
        self.assertFalse(self.has_file(app, f"{self.HOME}/Downloads/cache1.tmp"))
        self.assertFalse(self.has_file(app, f"{self.HOME}/Downloads/cache2.tmp"))
        self.assertTrue(self.has_file(app, f"{self.HOME}/Downloads/notes-old.txt"))

    def test_drag_between_windows_keeps_pointer_data(self):
        session = self.session()
        session.begin()
        app, left, right = self.two_windows(session)
        left.locator("[data-target='files:side:Downloads']").click()
        right.locator("[data-target='files:side:Pictures']").click()
        self.drag(session.page, left.locator("[data-target='files:item:beach.jpg']"), right.locator(".file-grid"))
        self.assertTrue(self.has_file(app, f"{self.HOME}/Pictures/beach.jpg"))
        events = ui_events(session.finish())
        start = next(e for e in events if e["kind"] == "drag_start")
        drop = next(e for e in events if e["kind"] == "drop")
        moves = [e for e in events if e["kind"] == "move" and start["t"] <= e["t"] <= drop["t"]]
        self.assertGreater(len(moves), 10)
        self.assertLessEqual({"x", "y", "w", "h"}, set(start["rect"]))
        self.assertLessEqual({"x", "y", "w", "h"}, set(drop["rect"]))
        self.assertNotIn(False, [e["focused"] for e in events if e["kind"] == "focus" and e["t"] > start["t"]][:-1])

    def test_dragging_a_selection_moves_every_file(self):
        session = self.session()
        session.begin()
        app, left, right = self.two_windows(session)
        left.locator("[data-target='files:side:Downloads']").click()
        right.locator("[data-target='files:side:Pictures']").click()
        left.locator("[data-target='files:item:beach.jpg']").click()
        left.locator("[data-target='files:item:garden.jpg']").click(modifiers=["Shift"])
        self.drag(session.page, left.locator("[data-target='files:item:family.jpg']"), right.locator(".file-grid"))
        for name in ("beach", "family", "garden"):
            self.assertTrue(self.has_file(app, f"{self.HOME}/Pictures/{name}.jpg"))

    def test_delete_key_removes_the_selection(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.target("dock:files").click()
        app.target("files:side:Downloads").click()
        app.target("files:item:cache1.tmp").click()
        app.target("files:item:cache2.tmp").click(modifiers=["Control"])
        session.page.keyboard.press("Delete")
        self.assertFalse(self.has_file(app, f"{self.HOME}/Downloads/cache1.tmp"))
        self.assertFalse(self.has_file(app, f"{self.HOME}/Downloads/cache2.tmp"))

    def test_rename_text_is_readable_on_a_selected_file(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.target("dock:files").click()
        app.target("files:side:Downloads").click()
        app.target("files:item:notes-old.txt").click(button="right")
        app.target("menu:Rename").click()
        colors = app.target("files:rename").evaluate(
            "el => { const s = getComputedStyle(el); return [s.color, s.backgroundColor]; }"
        )
        self.assertNotEqual(colors[0], colors[1])

    def test_board_drags_are_recorded_with_their_targets(self):
        session = self.session(chains="sort")
        session.begin()
        app = Driver(session)
        app.go("board.example")
        card = app.params("sort")["bugs"][0]
        self.drag(session.page, app.target(f"board:card:{card}"), app.target("board:column:Doing"))
        time.sleep(GATE_SETTLE_S)
        self.assertEqual(app.page.evaluate("id => libhuman.world.board.get(id)", card), "Doing")
        events = ui_events(session.finish())
        start = next(e for e in events if e["kind"] == "drag_start")
        drop = next(e for e in events if e["kind"] == "drop")
        self.assertEqual(drop["to"], "Doing")
        self.assertGreater(len([e for e in events if e["kind"] == "move" and start["t"] <= e["t"] <= drop["t"]]), 5)

    def test_unrelated_changes_do_not_lose_a_click(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.target("dock:files").click()
        box = app.target("files:side:Downloads").bounding_box()
        session.page.mouse.move(box["x"] + 10, box["y"] + 10)
        session.page.mouse.down()
        session.page.evaluate("libhuman.world.changed()")
        session.page.mouse.up()
        session.page.wait_for_selector("[data-target='files:item:beach.jpg']", timeout=2000)

    def test_double_click_opens_a_folder(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.target("dock:files").click()
        app.target("files:item:Downloads").dblclick()
        session.page.wait_for_selector("[data-target='files:item:beach.jpg']")

    def test_enter_after_rename_only_saves_the_name(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.target("dock:files").click()
        app.target("files:side:Downloads").click()
        app.target("files:item:notes-old.txt").click(button="right")
        app.target("menu:Rename").click()
        app.target("files:rename").fill("notes.txt")
        session.page.keyboard.press("Enter")
        self.assertTrue(self.has_file(app, f"{self.HOME}/Downloads/notes.txt"))
        self.assertEqual(session.page.locator(".window[data-app=notes]").count(), 0)

    def test_links_cannot_start_a_native_drag(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.go("shop.example")
        link = app.target("link:shop.example/p/p0")
        cancelled = link.evaluate(
            "el => !el.dispatchEvent(new DragEvent('dragstart', {bubbles: true, cancelable: true}))"
        )
        self.assertTrue(cancelled)


class ShortcutTest(Base):
    def app(self):
        session = self.session()
        session.begin()
        return Driver(session)

    def tabs(self, app):
        return app.page.locator(".tab").count()

    def press(self, app, *keys):
        for key in keys:
            app.page.keyboard.press(key)

    def line_after(self, app, text, *keys):
        app.show("terminal")
        line = app.target("terminal:line")
        line.fill(text)
        line.press("Home")
        line.press("ArrowRight")
        self.press(app, *keys)
        return line.input_value()

    def test_browser_tabs(self):
        app = self.app()
        app.go("shop.example")
        self.press(app, "Control+t")
        self.assertEqual(self.tabs(app), 2)
        self.press(app, "Control+w")
        self.assertEqual(self.tabs(app), 1)
        self.press(app, "Control+Shift+t")
        self.assertEqual(self.tabs(app), 2)
        self.press(app, "Control+t", "Control+1")
        self.assertEqual(app.target("browser:address").input_value(), "shop.example")
        self.press(app, "Control+9")
        self.assertIn("current", app.page.locator(".tab").nth(2).get_attribute("class"))
        self.press(app, "Control+PageUp")
        self.assertIn("current", app.page.locator(".tab").nth(1).get_attribute("class"))
        self.press(app, "Control+PageDown")
        self.assertIn("current", app.page.locator(".tab").nth(2).get_attribute("class"))

    def test_browser_address_history_and_reload(self):
        app = self.app()
        app.go("shop.example")
        app.go("bank.example")
        focused = "document.activeElement.dataset.target"
        for key in ("Control+l", "Alt+d", "F6"):
            app.page.evaluate("document.activeElement.blur()")
            self.press(app, key)
            self.assertEqual(app.page.evaluate(focused), "browser:address")
            self.press(app, "Escape")
        app.page.evaluate("document.activeElement.blur()")
        self.press(app, "Alt+ArrowLeft")
        app.page.wait_for_function(PAGE_LOADED)
        self.assertEqual(app.target("browser:address").input_value(), "shop.example")
        self.press(app, "Alt+ArrowRight")
        app.page.wait_for_function(PAGE_LOADED)
        self.assertEqual(app.target("browser:address").input_value(), "bank.example")
        self.press(app, "F5")
        self.assertFalse(app.page.evaluate(PAGE_LOADED))

    def test_browser_find_and_zoom(self):
        app = self.app()
        app.go("wiki.example/kestrel-point-lighthouse")
        self.press(app, "Control+f")
        app.page.keyboard.type("Overview")
        self.assertRegex(app.page.locator(".find output").inner_text(), r"1 of \d+")
        self.press(app, "Escape")
        self.assertEqual(app.page.locator(".find").is_visible(), False)
        self.press(app, "Control+=")
        self.assertEqual(app.page.evaluate("document.querySelector('.page').style.zoom"), "1.1")
        self.press(app, "Control+0")
        self.assertIn(app.page.evaluate("document.querySelector('.page').style.zoom"), ("1", ""))

    def test_desktop_window_keys(self):
        app = self.app()
        app.target("dock:notes").click()
        rect = "libhuman.desktop.active.rect"
        self.press(app, "Meta+ArrowLeft")
        self.assertEqual(app.page.evaluate(f"{rect}.x"), 0)
        self.assertEqual(app.page.evaluate(f"{rect}.w"), VIEWPORT["width"] / 2)
        self.press(app, "Meta+ArrowRight")
        self.assertEqual(app.page.evaluate(f"{rect}.x"), VIEWPORT["width"] / 2)
        self.press(app, "Meta+ArrowUp")
        self.assertEqual(app.page.evaluate(f"{rect}.w"), VIEWPORT["width"])
        self.press(app, "Meta+ArrowDown")
        self.assertFalse(app.page.evaluate("libhuman.desktop.active.maximized"))
        self.assertNotIn("in-overview", app.page.locator("#desktop").get_attribute("class") or "")
        self.press(app, "Meta+h")
        self.assertIsNone(app.page.evaluate("libhuman.desktop.active"))
        self.press(app, "Meta+d")
        self.assertEqual(app.page.evaluate("libhuman.desktop.active?.id"), "notes")
        self.press(app, "Alt+F4")
        self.assertEqual(app.page.locator(".window").count(), 0)

    def super_drag(self, app, from_x, from_y, to_x, to_y):
        app.page.keyboard.down("Meta")
        app.page.mouse.move(from_x, from_y)
        app.page.mouse.down()
        app.page.mouse.move(to_x, to_y, steps=6)
        app.page.mouse.up()
        app.page.keyboard.up("Meta")

    def test_super_drag_moves_a_window_from_anywhere_inside_it(self):
        app = self.app()
        app.target("dock:notes").click()
        app.page.evaluate("libhuman.desktop.active.place(300, 200, 640, 480)")
        self.super_drag(app, 500, 400, 700, 500)
        rect = app.page.evaluate("libhuman.desktop.active.rect")
        self.assertEqual((rect["x"], rect["y"]), (500, 300))
        self.assertNotIn("in-overview", app.page.locator("#desktop").get_attribute("class") or "")

    def test_super_drag_tiles_and_maximizes_at_the_edges(self):
        app = self.app()
        app.target("dock:notes").click()
        rect = "libhuman.desktop.active.rect"
        app.page.evaluate("libhuman.desktop.active.place(300, 200, 640, 480)")
        self.super_drag(app, 500, 400, 2, 500)
        self.assertEqual(app.page.evaluate(rect)["x"], 0)
        self.assertEqual(app.page.evaluate(rect)["w"], VIEWPORT["width"] / 2)
        self.super_drag(app, 500, 400, VIEWPORT["width"] - 2, 500)
        self.assertEqual(app.page.evaluate(rect)["x"], VIEWPORT["width"] / 2)
        self.super_drag(app, 1400, 400, 1400, 34)
        self.assertTrue(app.page.evaluate("libhuman.desktop.active.maximized"))

    def test_super_drag_does_not_touch_what_is_under_the_pointer(self):
        app = self.app()
        app.target("dock:files").click()
        app.page.evaluate("libhuman.desktop.active.place(300, 200, 760, 480)")
        box = app.target("files:item:Downloads").bounding_box()
        self.super_drag(app, box["x"] + 20, box["y"] + 20, box["x"] + 220, box["y"] + 120)
        self.assertEqual(app.page.evaluate("libhuman.desktop.active.rect.x"), 500)
        self.assertEqual(app.page.locator(".drag-ghost").count(), 0)
        self.assertEqual(app.page.locator(".file.selected").count(), 0)

    def test_desktop_launch_and_overview(self):
        app = self.app()
        self.press(app, "Control+Alt+t")
        self.assertEqual(app.page.evaluate("libhuman.desktop.active?.id"), "terminal")
        self.press(app, "Meta+1")
        self.assertEqual(app.page.evaluate("libhuman.desktop.active?.id"), "browser")
        self.press(app, "Meta")
        self.assertIn("in-overview", app.page.locator("#desktop").get_attribute("class"))
        self.press(app, "Escape")
        self.assertNotIn("in-overview", app.page.locator("#desktop").get_attribute("class"))
        self.press(app, "Control+n")
        self.assertEqual(app.page.locator(".window[data-app=browser]").count(), 2)
        self.press(app, "Alt+`")
        self.press(app, "Control+q")
        self.assertEqual(app.page.locator(".window[data-app=browser]").count(), 0)

    def test_terminal_line_editing(self):
        app = self.app()
        self.assertEqual(self.line_after(app, "hello world", "Control+k"), "h")
        self.assertEqual(self.line_after(app, "hello world", "Control+e", "Control+w"), "hello ")
        self.assertEqual(self.line_after(app, "hello world", "Control+e", "Alt+Backspace"), "hello ")
        self.assertEqual(self.line_after(app, "hello world", "Control+e", "Control+u"), "")
        self.press(app, "Control+y")
        self.assertEqual(app.target("terminal:line").input_value(), "hello world")
        self.assertEqual(self.line_after(app, "hello world", "Control+a", "Alt+f", "Control+k"), "hello")
        self.assertEqual(self.line_after(app, "hello world", "Control+d"), "hllo world")

    def test_terminal_history_and_exit(self):
        app = self.app()
        app.run("echo first")
        app.run("echo second")
        line = app.target("terminal:line")
        self.press(app, "Control+p", "Control+p")
        self.assertEqual(line.input_value(), "echo first")
        self.press(app, "Control+n")
        self.assertEqual(line.input_value(), "echo second")
        line.fill("")
        self.press(app, "Control+r")
        app.page.keyboard.type("fir")
        self.press(app, "Enter")
        self.assertEqual(app.page.locator(".terminal .output").inner_text().count("echo first"), 2)
        self.press(app, "Control+d")
        self.assertEqual(app.page.locator(".window[data-app=terminal]").count(), 0)

    def test_files_keys(self):
        app = self.app()
        home = FilesTest.HOME
        exists = "path => libhuman.world.files.has(path)"
        app.target("dock:files").click()
        app.target("files:side:Downloads").click()
        app.target("files:item:beach.jpg").click()
        self.press(app, "Control+c")
        app.target("files:side:Pictures").click()
        self.press(app, "Control+v")
        self.assertTrue(app.page.evaluate(exists, f"{home}/Pictures/beach.jpg"))
        self.assertTrue(app.page.evaluate(exists, f"{home}/Downloads/beach.jpg"))
        app.target("files:side:Downloads").click()
        app.target("files:item:garden.jpg").click()
        self.press(app, "Control+x")
        app.target("files:side:Pictures").click()
        self.press(app, "Control+v")
        self.assertFalse(app.page.evaluate(exists, f"{home}/Downloads/garden.jpg"))
        self.press(app, "Control+Shift+n")
        app.target("files:rename").fill("Trips")
        self.press(app, "Enter")
        self.assertTrue(app.page.evaluate("path => libhuman.world.isDir(path)", f"{home}/Pictures/Trips"))
        self.press(app, "Alt+ArrowUp")
        app.page.wait_for_selector("[data-target='files:item:Pictures']")
        self.press(app, "Control+a")
        self.assertGreater(app.page.locator(".file.selected").count(), 3)


class GuideTest(Base):
    """the user should never have to guess which app to open or what to do in it."""

    def checklist(self, session):
        step = session.page.locator("#checklist .current").first.inner_text()
        return step, session.page.locator("#checklist .how li").all_inner_texts()

    def skip(self, session, step):
        session.page.keyboard.press("Control+Alt+s")
        wait_for(lambda: self.checklist(session)[0] != step, "next step")

    def test_every_step_names_an_app_and_its_actions_on_screen(self):
        for chain in sorted(CHAINS):
            session = self.session(chains=chain)
            session.begin()
            count = session.page.locator("#checklist > ol > li").count()
            for index in range(count):
                step, actions = self.checklist(session)
                with self.subTest(chain=chain, step=index):
                    self.assertRegex(step, APP_NAMES)
                    self.assertGreaterEqual(len(actions), 2)
                    box = session.page.locator("#checklist").bounding_box()
                    self.assertLessEqual(box["y"] + box["height"], VIEWPORT["height"])
                if index < count - 1:
                    self.skip(session, step)
            session.finish()

    def test_actions_are_shown_only_for_the_current_step(self):
        session = self.session(chains="sort")
        session.begin()
        first = self.checklist(session)[1]
        self.assertTrue(any("Doing" in action for action in first))
        session.page.keyboard.press("Control+Alt+s")
        wait_for(lambda: self.checklist(session)[1] != first, "next step actions")
        self.assertFalse(any("Doing" in action for action in self.checklist(session)[1]))

    def test_the_interface_starts_dark_and_tidy_leaves_it_dark(self):
        session = self.session(chains="tidy")
        session.begin()
        self.assertTrue(session.page.evaluate("document.body.classList.contains('dark')"))
        SOLVERS["tidy"](Driver(session))
        events = ui_events(session.wait_done())
        self.assertEqual(len([e for e in events if e["kind"] == "step_done"]), 4)

    def test_the_brief_says_where_the_actions_appear(self):
        session = self.session(chains="order")
        session.page.goto(session.url)
        session.page.click("[data-target=begin]")
        session.page.wait_for_selector("#brief")
        self.assertIn("top right", session.page.locator("#brief").inner_text())

    def test_the_tidy_actions_delete_both_tmp_files(self):
        session = self.session(chains="tidy")
        session.begin()
        app = Driver(session)
        app.show("files")
        app.click("files:side:Downloads")
        app.click("files:item:cache1.tmp")
        session.page.keyboard.down("Control")
        app.click("files:item:cache2.tmp")
        session.page.keyboard.up("Control")
        session.page.keyboard.press("Delete")
        self.assertEqual(session.page.locator("[data-target$='.tmp']").count(), 0)

    def test_the_deploy_actions_count_one_service_and_recall_the_command(self):
        session = self.session(chains="deploy")
        session.begin()
        app = Driver(session)
        app.run("cd ~/projects/api/logs")
        app.run("grep ERROR app.log | grep -c billing")
        session.page.keyboard.press("ArrowUp")
        self.assertEqual(app.value("terminal:line"), "grep ERROR app.log | grep -c billing")
        self.assertRegex(session.page.locator(".terminal").inner_text(), r"\n\d+\n")

    def test_closing_the_extra_tab_returns_to_the_email(self):
        session = self.session(chains="order")
        session.begin()
        app = Driver(session)
        app.go("mail.example/read/order")
        session.page.keyboard.press("Control+t")
        session.page.keyboard.press("Control+l")
        session.page.keyboard.type("shop.example")
        session.page.keyboard.press("Enter")
        session.page.wait_for_selector("text=Supply Depot")
        session.page.keyboard.press("Control+w")
        session.page.wait_for_selector("text=Supplies for the new desks")


def random_export():
    """return an exported model file with random weights, so tests need no recorded data."""
    rng = random.Random(SEED)

    def matrix(rows, columns):
        return [[rng.gauss(0, 0.1) for _ in range(columns)] for _ in range(rows)]

    def network(inputs, outputs, hidden, **extra):
        return {
            "gru.weight_ih_l0": matrix(3 * hidden, inputs), "gru.weight_hh_l0": matrix(3 * hidden, hidden),
            "gru.bias_ih_l0": matrix(1, 3 * hidden)[0], "gru.bias_hh_l0": matrix(1, 3 * hidden)[0],
            "head.weight": matrix(5 * (1 + 2 * outputs), hidden), "head.bias": matrix(1, 5 * (1 + 2 * outputs))[0],
            **extra,
        }  # fmt: skip

    models = {
        "pointer": network(5, 2, 8), "keys": network(34, 2, 8, **{"embedding.weight": matrix(72, 16)}),
        "plan": network(7, 4, 8, **{"stop.weight": matrix(1, 8), "stop.bias": [0.0]}),
        "clicks": network(5, 4, 4), "doubles": network(1, 3, 4), "drags": network(3, 4, 4), "scroll": network(3, 2, 4),
        "pauses": network(8, 1, 4), "mistakes": network(1, 3, 4), "spatial": network(1, 3, 4),
    }  # fmt: skip
    return {"models": models, "mistakes": {"printed": 100, "by_backspace": 6, "by_word": 3, "by_arrows": 3}}


def fastest_stroke(points):
    """return the highest mean speed of any stroke in a reach, where a repeated point ends a stroke.
    a pointer held at the edge of the screen repeats its point without having moved at all.
    """
    fastest, at, x, y, from_at, from_x, from_y = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
    for wait, px, py in points:
        if math.hypot(px - x, py - y) < 1e-6:
            if at > from_at:
                fastest = max(fastest, math.hypot(x - from_x, y - from_y) / (at - from_at))
            at, from_at, from_x, from_y = at + wait, at + wait, px, py
            continue
        at, x, y = at + wait, px, py
    return fastest


class TrainedTest(unittest.TestCase):
    def test_a_trained_file_or_the_hand_tuned_backend_plays_and_anything_else_is_refused(self):
        with tempfile.TemporaryDirectory() as base:
            trained = Path(base) / "trained.json"
            trained.write_text(json.dumps(random_export()), encoding="utf-8")
            for path in (trained, Path(HEURISTIC)):
                self.assertTrue(load_model(path, SEED).click(500, 300, 80, 30)[0])
            hand_built = Path(base) / "model.json"
            hand_built.write_text(json.dumps({"quantiles": {}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_model(hand_built, SEED)

    def test_a_reach_ends_exactly_on_its_target_and_repeats_for_a_seed(self):
        first = from_export(random_export(), SEED).reach(10, 20, 900, 400, 40, 20)
        self.assertEqual(first[-1][1:], (900, 400))
        self.assertEqual(first, from_export(random_export(), SEED).reach(10, 20, 900, 400, 40, 20))

    def test_a_desktop_curve_turns_counts_into_pixels_and_a_reach_still_lands(self):
        exported = random_export() | {"desktop": {"gain_curve": [[0.2, DESKTOP_GAIN], [8.0, DESKTOP_GAIN]]}}
        for seed in range(20):
            points = from_export(exported, seed).reach(0, 0, 2400, 1300, 40, 20)
            self.assertEqual(points[-1][1:], (2400, 1300))
            self.assertLessEqual(fastest_stroke(points), MAX_MEAN_SPEED * DESKTOP_GAIN * 1.1)

    def test_a_trained_reach_on_a_host_moves_as_it_looked_on_the_recorded_desktop(self):
        # the same reach in pixels was a longer one for the hand where each count showed as fewer
        # pixels, so it takes longer, while the host still gets the counts its own gain needs
        def reach(desktop_gain):
            desktop = {"gain_curve": [[0.2, desktop_gain], [8.0, desktop_gain]], "pixels_per_count": desktop_gain}
            exported, spent = random_export() | {"desktop": desktop}, []
            for seed in range(20):
                model = human.from_export(exported, seed)
                model.configure(gain=1.0)
                model.set_position(100, 100)
                reports = model.move_to(900, 500, 40, 20)
                self.assertEqual((sum(r[1] for r in reports), sum(r[2] for r in reports)), (800, 400))
                spent.append(sum(r[0] for r in reports))
            return sorted(spent)[len(spent) // 2]

        self.assertGreater(reach(DESKTOP_GAIN), 1.5 * reach(1.0))

    def test_no_stroke_covers_its_path_faster_than_a_hand_can(self):
        # a stroke that wanders covers more than the distance between its ends, and that is what
        # the hand has to move
        for seed in range(40):
            model = human.from_export(random_export(), seed)
            model.configure(gain=1.0)
            model.set_position(100, 100)
            stroke, fastest = [], 0.0
            for report in [*model.move_to(1500, 900, 30, 30), (STILL_MS + 1, 0, 0)]:
                if report[0] > STILL_MS and stroke:
                    path = sum(math.hypot(r[1], r[2]) for r in stroke)
                    fastest = max(fastest, path / max(sum(r[0] for r in stroke[1:]), 1.0))
                    stroke = []
                stroke.append(report)
            self.assertLessEqual(fastest, MAX_MEAN_SPEED * 1.1, seed)

    def test_no_stroke_moves_faster_than_a_hand_can(self):
        for seed in range(20):
            points = from_export(random_export(), seed).reach(0, 0, 2400, 1300, 40, 20)
            self.assertLessEqual(fastest_stroke(points), MAX_MEAN_SPEED + 0.5)

    def test_a_plan_cannot_stop_while_the_target_is_far_away(self):
        exported = random_export()
        exported["models"]["plan"]["stop.bias"] = [40.0]
        points = from_export(exported, SEED).reach(0, 0, 3 * MAX_LAST_STROKE, 0, 40, 20)
        strokes = 1 + sum(1 for a, b in pairwise(points) if math.hypot(a[1] - b[1], a[2] - b[2]) < 1e-6)
        self.assertGreater(strokes, 2)

    def test_a_network_that_saw_no_data_is_not_used(self):
        exported = random_export()
        exported["models"]["holds"] = exported["models"]["mistakes"]
        exported["report"] = {"holds": {"history": [[0.0, 0.0]]}, "clicks": {"history": [[0.5, 0.5]]}}
        model = from_export(exported, SEED)
        for _ in range(20):
            self.assertAlmostEqual(model.hold_time(6000, False), 6000, delta=1500)

    def test_a_network_checked_only_against_held_out_data_is_not_used(self):
        exported = random_export()
        exported["models"]["holds"] = exported["models"]["mistakes"]
        exported["report"] = {"holds": {"history": [[0.0, 1.75]]}}
        model = from_export(exported, SEED)
        for _ in range(20):
            self.assertAlmostEqual(model.hold_time(6000, False), 6000, delta=1500)

    def test_keys_in_a_row_wait_only_for_the_key_flow_as_training_left_them_out(self):
        model = from_export(random_export(), SEED)
        for shown in (0, 40, 400):
            self.assertEqual(model.pause("key", "key", shown, False), 0.0)
            self.assertEqual(model.pause("wheel", "wheel", shown, False), 0.0)

    def test_no_typed_key_is_held_long_enough_for_the_host_to_repeat_it(self):
        for seed in range(30):
            down = {}
            for at, action, key in from_export(random_export(), seed).typing("order 4417 ships at noon"):
                if action == "down":
                    down.setdefault(key, []).append(at)
                elif key not in ("Shift", "Control", "Alt"):
                    self.assertLessEqual(at - down[key].pop(0), MAX_KEY_HOLD_MS + 1, (seed, key))

    def test_typing_always_ends_with_the_intended_text_after_repairs(self):
        text = "the quick brown fox jumps over the lazy dog"
        for seed in range(30):
            model = from_export(random_export(), seed)
            model.set_mistake_rate(0.2)
            events = model.typing(text)
            self.assertEqual(apply_keys(events), text, seed)
            self.assertEqual([e[0] for e in events], sorted(e[0] for e in events))

    def test_a_word_erased_in_the_terminal_is_retyped_from_the_last_space(self):
        # readline's ctrl+w takes everything back to the last space, slashes and dots included
        text = "mv ~/Pictures/photo.jpg ~/archive/old"
        for seed in range(40):
            model = from_export(random_export(), seed)
            model.set_mistake_rate(0.3)
            self.assertEqual(apply_keys(model.typing(text, True)), text, seed)

    def test_repairs_use_each_method_the_user_uses(self):
        keys = set()
        for seed in range(30):
            model = from_export(random_export(), seed)
            model.set_mistake_rate(0.2)
            keys |= {event[2] for event in model.typing("the quick brown fox jumps over")}
        self.assertLessEqual({"Backspace", "Control", "ArrowLeft"}, keys)


class ShapesTest(unittest.TestCase):
    def test_resampling_a_smooth_stroke_does_not_invent_jitter(self):
        model = human.load(HEURISTIC, SEED)
        model.configure(jitter=0, variance=0)
        goal = [[0.0, 0.0, 0.6, 0.2]] * 40
        self.assertLess(jitter(hand_tuned(model, goal)), 0.15)

    def test_a_hand_tuned_stroke_up_and_to_the_left_still_reaches_its_goal(self):
        goal = [[0.0, 0.0, -0.6, -0.2]] * 40
        made = hand_tuned(human.load(HEURISTIC, SEED), goal)
        self.assertAlmostEqual(sum(step[0] for step in made), -600.0, delta=1.0)
        self.assertAlmostEqual(sum(step[1] for step in made), -200.0, delta=1.0)

    def test_a_stroke_that_backs_off_first_shows_how_far_it_strayed_and_how_it_ended(self):
        measured = shapes([[[-20.0, 0.0]] * 10 + [[30.0, 0.0]] * 40])
        self.assertAlmostEqual(measured["stray_p99"], 1.2)
        self.assertAlmostEqual(measured["last_step_p99"], 0.03)


def typed(*keys, target="notes:text"):
    """return keydown and keyup events for keys, a step apart. "ctrl+x" holds control for that key."""
    events, now = [], 0.0
    for name in keys:
        *mods, key = name.split("+") if len(name) > 1 and "+" in name else [name]
        held = [{"ctrl": "Control", "alt": "Alt"}[mod] for mod in mods]
        for each in [*held, key]:
            now += 100
            events.append({"kind": "keydown", "t": now, "key": each, "code": each, "repeat": False, "target": target})
        for each in [key, *held]:
            now += 10
            events.append({"kind": "keyup", "t": now, "key": each, "code": each, "repeat": False, "target": target})
    return events


def apply_keys(events):
    """play (at, action, key) on a small line editor, so a plan can be checked without a browser."""
    text, caret, control = "", 0, False
    for _, action, key in events:
        if key == "Control":
            control = action == "down"
        elif action != "down":
            continue
        elif key == "Backspace" and control or (key == "w" and control):
            start = text.rstrip()[:caret].rfind(" ") + 1
            text, caret = text[:start] + text[caret:], start
        elif key == "Backspace":
            text, caret = text[: caret - 1] + text[caret:], caret - 1
        elif key == "ArrowLeft":
            caret -= 1
        elif key == "End":
            caret = len(text)
        elif len(key) == 1 or key == "Enter":
            text, caret = text[:caret] + ("\n" if key == "Enter" else key) + text[caret:], caret + 1
    return text


class TypingRepairTest(unittest.TestCase):
    def repairs(self, *keys, target="notes:text"):
        return mistake_rows(typed(*keys, target=target))[:2]

    def test_shortcuts_are_not_typing(self):
        _, kinds = self.repairs("a", "ctrl+c", "ctrl+v", "b")
        self.assertEqual(kinds["printed"], 2)

    def test_ctrl_backspace_erases_a_word_everywhere(self):
        rows, kinds = self.repairs("h", "i", " ", "t", "h", "e", "r", "ctrl+Backspace", "x")
        self.assertEqual(kinds["by_word"], 1)
        self.assertAlmostEqual(math.expm1(rows[0][1][1] * 3), 4, delta=0.01)

    def test_ctrl_w_is_a_repair_in_the_terminal_and_nowhere_else(self):
        self.assertEqual(self.repairs("a", "b", "ctrl+w", target="terminal:line")[1]["by_word"], 1)
        self.assertEqual(self.repairs("a", "b", "ctrl+w", target="browser:address")[1]["by_word"], 0)

    def test_alt_backspace_is_a_word_erase_in_the_terminal(self):
        self.assertEqual(self.repairs("a", "alt+Backspace", target="terminal:line")[1]["by_word"], 1)

    def test_moving_back_with_arrows_to_fix_a_word_is_a_spatial_edit(self):
        _, kinds = self.repairs("a", "b", "c", "ArrowLeft", "ArrowLeft", "Backspace", "x", "End")
        self.assertEqual(kinds["by_arrows"], 1)

    def test_clicking_into_text_to_fix_it_is_a_spatial_edit(self):
        events = typed("a", "b", "c")
        click = {"kind": "press", "t": 450.0, "button": 0, "x": 1, "y": 1, "target": "notes:text"}
        rows = sorted([*events, click, *[{**e, "t": e["t"] + 500} for e in typed("Backspace")]], key=lambda e: e["t"])
        self.assertEqual(mistake_rows(rows)[1]["by_click"], 1)

    def test_typing_on_after_moving_the_caret_is_not_swallowed_as_a_repair(self):
        _, kinds = self.repairs("a", "b", "ArrowLeft", *"plain text carrying on")
        self.assertEqual(kinds["printed"], 24)
        self.assertEqual(kinds["by_arrows"], 0)

    def test_inserting_a_letter_and_going_back_is_a_repair(self):
        _, kinds = self.repairs("a", "c", "d", "ArrowLeft", "ArrowLeft", "b", "End", "e")
        self.assertEqual(kinds["by_arrows"], 1)
        self.assertEqual(kinds["printed"], 5)

    def test_a_lost_key_release_does_not_turn_later_typing_into_shortcuts(self):
        lost = [{"kind": "keydown", "t": 0.0, "key": "Control", "code": "Control", "repeat": False, "target": None}]
        later = [{**event, "t": event["t"] + 10000} for event in typed("a", "b", "c")]
        self.assertEqual(mistake_rows([*lost, *later])[1]["printed"], 3)

    def test_modifiers_recorded_on_a_key_are_trusted_over_earlier_events(self):
        press = {"kind": "keydown", "t": 5.0, "key": "c", "code": "KeyC", "repeat": False, "target": "notes:text"}
        flags = {"ctrl": False, "alt": False, "meta": False, "shift": False}
        held = [{"kind": "keydown", "t": 0.0, "key": "Control", "code": "Control", "repeat": False, "target": None}]
        self.assertEqual(mistake_rows([*held, {**press, **flags}])[1]["printed"], 1)
        self.assertEqual(mistake_rows([{**press, **flags, "ctrl": True}])[1]["printed"], 0)

    def test_shortcut_letters_are_left_out_of_typed_runs(self):
        keys = [e for e in typed("a", "b", "ctrl+w", "c", "d", "e", "f", "g", "h", "i")]
        tokens = [row[0] for run in key_runs(keys) for row in run]
        self.assertEqual(len(tokens), 9)

    def test_jumping_back_by_word_with_ctrl_arrows_is_a_spatial_edit(self):
        _, kinds = self.repairs("a", "b", "ctrl+ArrowLeft", "x", "ctrl+End")
        self.assertEqual(kinds["by_arrows"], 1)

    def test_arrows_that_edit_nothing_are_not_a_repair(self):
        _, kinds = self.repairs("a", "ArrowLeft", "ArrowRight")
        self.assertEqual(kinds["by_arrows"], 0)


def moved(t, x, y):
    return {"kind": "move", "t": t, "x": x, "y": y, "buttons": 0}


class PauseTest(unittest.TestCase):
    def test_a_pause_lasts_until_the_hand_sets_off_not_until_it_first_twitches(self):
        press = {"kind": "press", "t": 0.0, "button": 0, "x": 0, "y": 0, "target": "a", "rect": {}}
        twitch = [moved(100.0 + index * 5, 10 + index, 10) for index in range(6)]
        reach = [moved(3000.0 + index * 5, 20 + index * 20, 10) for index in range(30)]
        next_press = {"kind": "press", "t": 3300.0, "button": 0, "x": 600, "y": 10, "target": "b", "rect": {}}
        events = [press, *twitch, *reach, next_press]
        rows = pause_rows(Timeline(events), events)
        self.assertAlmostEqual(math.expm1(rows[0][1][0] * 8), 3000, delta=5)

    def test_moving_from_mouse_to_keyboard_is_labeled_as_that(self):
        press = {"kind": "press", "t": 0.0, "button": 0, "x": 0, "y": 0, "target": "a", "rect": {}}
        release = {"kind": "release", "t": 100.0, "button": 0, "x": 0, "y": 0, "target": "a", "rect": {}}
        logged = {"kind": "press", "t": 700.0, "key": "a", "code": "KeyA", "target": "a", "rect": {}}
        down = {"kind": "keydown", "t": 700.0, "key": "a", "code": "KeyA", "repeat": False, "target": "a"}
        events = [press, release, logged, down]
        rows = pause_rows(Timeline(events), events)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0][:6], [1.0, 0.0, 0.0, 0.0, 1.0, 0.0])
        self.assertAlmostEqual(math.expm1(rows[0][1][0] * 8), 600, delta=5)

    def test_a_pause_starts_at_the_release_so_a_hold_is_not_counted_twice(self):
        press = {"kind": "press", "t": 0.0, "button": 0, "x": 0, "y": 0, "target": "a", "rect": {}}
        release = {"kind": "release", "t": 2000.0, "button": 0, "x": 0, "y": 0, "target": "a", "rect": {}}
        reach = [moved(2500.0 + index * 5, 20 + index * 20, 10) for index in range(30)]
        next_press = {"kind": "press", "t": 2800.0, "button": 0, "x": 600, "y": 10, "target": "b", "rect": {}}
        events = [press, release, *reach, next_press]
        rows = pause_rows(Timeline(events), events)
        self.assertAlmostEqual(math.expm1(rows[0][1][0] * 8), 500, delta=5)

    def test_keys_in_a_row_are_left_to_the_key_flow_unless_a_new_step_came_between(self):
        first = {"kind": "keydown", "t": 0.0, "key": "Enter", "code": "Enter", "repeat": False, "target": "a"}
        second = {"kind": "keydown", "t": 1200.0, "key": "a", "code": "KeyA", "repeat": False, "target": "a"}
        self.assertEqual(pause_rows(Timeline([first, second]), [first, second]), [])
        events = [first, {"kind": "step_start", "t": 300.0}, second]
        rows = pause_rows(Timeline(events), events)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0][:6], [0.0, 1.0, 0.0, 0.0, 1.0, 0.0])
        self.assertEqual(rows[0][0][7], 1.0)


class PlanTest(unittest.TestCase):
    def test_a_chunk_from_the_core_plays_on_one_clock_in_absolute_pixels(self):
        model = human.load(HEURISTIC, SEED)
        model.set_position(10, 10)
        reach, _ = model.click(540, 315, 80, 30, button=2, clicks=2)
        actions = as_plan(reach + model.next()[0]).actions
        self.assertEqual([action[0] for action in actions], sorted(action[0] for action in actions))
        moves = [action for action in actions if action[1] == "move"]
        self.assertEqual(moves[len(reach) - 1][2:], reach[-1][4:])
        self.assertEqual(moves[-1][2:], tuple(model.position()))
        self.assertEqual(
            [action[1:] for action in actions if action[1] != "move"],
            [("down", "right", 1), ("up", "right", 1), ("down", "right", 2), ("up", "right", 2), ("wait",)],
        )

    def test_keys_and_the_wheel_play_as_the_page_takes_them(self):
        model = human.load(HEURISTIC, SEED)
        chord = as_plan(model.chord(chord_keys("Control+a"))[0]).actions
        self.assertEqual([action[1:] for action in chord][:2], [("key_down", "Control"), ("key_down", "a")])
        wheel = [action[2] for action in as_plan(model.wheel(3)[0]).actions if action[1] == "wheel"]
        self.assertEqual(sum(wheel), 3 * WHEEL_DELTA)


def as_raw(path, gain=RAW_GAIN):
    """give a recorded session the raw input its mouse would have sent: counts are pixels over the
    gain, and the device clock runs RAW_OFFSET_MS ahead of the browser's.
    """
    moves = [event for event in ui_events(path) if event["kind"] == "move"]
    rows, sent = ["us,device,type,code,value"], (round(moves[0]["x"] / gain), round(moves[0]["y"] / gain))
    for move in moves[1:]:
        want = (round(move["x"] / gain), round(move["y"] / gain))
        if want != sent:
            us = int((move["t"] + RAW_OFFSET_MS) * 1000)
            rows += [f"{us},0,2,0,{want[0] - sent[0]}", f"{us},0,2,1,{want[1] - sent[1]}", f"{us},0,0,0,0"]
            sent = want
    (path / "input.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    meta = json.loads((path / "session.json").read_text(encoding="utf-8"))
    meta |= {"raw": True, "clock": {"matches": 0, "evdev_minus_browser_ms": RAW_OFFSET_MS, "spread_ms": 0}}
    (path / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    return path


class SegmentTest(Base):
    """a session cut into behaviors must link each path to the action it led to."""

    def test_pointer_motion_is_in_counts_and_sizes_follow_the_gain(self):
        session = self.session(chains="drill-click", interrupt=0)
        session.begin()
        page = session.page
        box = page.locator("[data-target='drill:target']").bounding_box()
        page.mouse.move(100, 100)
        time.sleep(1)
        to = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.move(*to, steps=20)
        page.mouse.down()
        page.mouse.up()
        path = session.finish()
        self.assertEqual(segments(path)["reaches"], [], "no raw input, no pointer motion")
        self.assertEqual(examples(path)["strokes"], [])
        found = segments(as_raw(path))
        inputs, _ = found["reaches"][-1][0]
        counts = math.hypot(to[0] - 100, to[1] - 100) / RAW_GAIN
        self.assertAlmostEqual(math.expm1(inputs[0] * 8), counts, delta=counts * 0.05)
        self.assertAlmostEqual(math.expm1(inputs[1] * 6), box["width"] / RAW_GAIN, delta=box["width"] * 0.1)
        self.assertTrue(examples(path)["strokes"])
        curve = gain_curve(curve_samples(path, ui_events(path)))
        self.assertTrue(all(abs(ratio - RAW_GAIN) < 0.05 for _, ratio in curve), curve)

    def test_raw_motion_before_the_session_starts_is_left_out(self):
        session = self.session(chains="drill-click", interrupt=0)
        session.begin()
        session.page.mouse.move(100, 100)
        session.page.mouse.move(900, 600, steps=30)
        path = as_raw(session.finish())
        events = load(path)
        started = next(event["t"] for event in events if event["kind"] == "start")
        before = count_moves(path, events)
        early = int((started - 300 + RAW_OFFSET_MS) * 1000)
        rows = (path / "input.csv").read_text(encoding="utf-8").splitlines()
        rows[1:1] = [f"{early},0,2,0,700", f"{early},0,0,0,0"]
        (path / "input.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        self.assertTrue(before)
        self.assertEqual(count_moves(path, events), before)

    def test_small_nudges_of_a_resting_hand_are_fidgets_and_a_larger_move_ends_the_rest(self):
        session = self.session(chains="drill-click", interrupt=0)
        session.begin()
        page = session.page
        page.mouse.move(600, 600)
        for _ in range(2):
            time.sleep(1.2)
            page.mouse.move(page_x := 600 + FIDGET_PX, 600, steps=4)
            page.mouse.move(600, 600, steps=4)
        time.sleep(1.2)
        page.mouse.move(600 + UNDERLINE_PX, 600, steps=20)
        time.sleep(1.2)
        page.mouse.move(page_x, 620, steps=4)
        found = segments(as_raw(session.finish()))
        (stretch,) = [stretch for stretch in found["fidgets"] if len(stretch) > 1]
        nudges, (_, still) = stretch[:-1], stretch[-1]
        self.assertEqual(len(nudges), 2, nudges)
        self.assertEqual([step[0][0] for step in nudges], [1.0, 0.0], "the first of a rest is marked")
        for _, (gap, size, *_, censored) in nudges:
            self.assertEqual(censored, 0.0)
            self.assertAlmostEqual(math.expm1(gap * 8), 1200, delta=400)
            self.assertLess(math.expm1(size * 3), 60)
        self.assertEqual(still[-1], 1.0, "the rest ends while a wait is still running")
        self.assertAlmostEqual(math.expm1(still[0] * 8), 1200, delta=400)

    def test_a_rest_with_no_nudge_still_says_how_long_the_hand_kept_still(self):
        session = self.session(chains="drill-click", interrupt=0)
        session.begin()
        session.page.mouse.move(600, 600)
        time.sleep(STILL_REST_S)
        session.page.mouse.move(600 + UNDERLINE_PX, 600, steps=20)
        time.sleep(STILL_REST_S)
        path = as_raw(session.finish())
        found, events = segments(path), ui_events(path)
        stills = [stretch for stretch in found["fidgets"] if len(stretch) == 1 and stretch[0][1][-1] == 1.0]
        self.assertTrue(stills, found["fidgets"])
        waited = max(math.expm1(stretch[0][1][0] * 8) for stretch in stills)
        released = max(e["t"] for e in events if e["kind"] == "release")
        moved = (e for e in events if e["kind"] == "move" and e["t"] > released)
        underline = next(e["t"] for e in moved if e["x"] > 600 + FIDGET_PX)
        self.assertAlmostEqual(waited, underline - released, delta=STILL_SLACK_MS)

    def test_motion_while_reading_trains_reading_and_not_fidgets(self):
        session = self.session(chains="drill-read", interrupt=0, trials=1)
        session.begin()
        page = session.page
        page.mouse.move(600, 600)
        for _ in range(2):
            time.sleep(1.2)
            page.mouse.move(600 + FIDGET_PX, 600, steps=4)
            page.mouse.move(600, 600, steps=4)
        time.sleep(1.2)
        page.locator("[data-target='drill:done']").click()
        found = segments(as_raw(session.finish()))
        self.assertEqual(found["fidgets"], [])
        self.assertEqual(len(found["reading"]), 1)
        (words,), (read,) = found["reading"][0]
        self.assertGreater(math.expm1(words * 6), 0)
        self.assertGreater(math.expm1(read * 8), 3600)

    def test_the_pointer_while_reading_is_recorded_against_the_passage(self):
        session = self.session(chains="drill-read", interrupt=0, trials=1)
        session.begin()
        page = session.page
        text = page.locator("#drill .drill-passage").bounding_box()
        page.mouse.move(text["x"], text["y"] + 10)
        for step in range(1, 11):
            time.sleep(0.1)
            page.mouse.move(text["x"] + text["width"] * step / 10, text["y"] + 10, steps=3)
        time.sleep(0.2)
        page.locator("[data-target='drill:done']").click()
        found = segments(as_raw(session.finish()))
        (path,) = found["read_paths"]
        self.assertGreater(len(path), 10)
        across = [inputs[0] for inputs, _ in path]
        self.assertLess(min(across), 0.2)
        self.assertGreater(max(across), 0.8)
        self.assertTrue(all(0 <= inputs[2] <= 1 for inputs, _ in path), "progress through the reading")

    def test_edits_and_the_caret_are_recorded(self):
        session = self.session(chains="drill-type", interrupt=0)
        session.begin()
        page = session.page
        page.keyboard.type("abc")
        page.keyboard.press("ArrowLeft")
        page.wait_for_timeout(100)
        page.keyboard.press("Backspace")
        events = ui_events(session.finish())
        edits = [e for e in events if e["kind"] == "edit"]
        self.assertEqual(edits[-1]["type"], "deleteContentBackward")
        self.assertEqual((edits[-1]["start"], edits[-1]["length"]), (1, 2))
        carets = [e for e in events if e["kind"] == "caret"]
        self.assertIn((2, 2), [(e["start"], e["end"]) for e in carets])

    def test_a_reach_is_linked_to_the_click_it_ended_in(self):
        session = self.session(chains="drill-click", interrupt=0)
        session.begin()
        page = session.page
        box = page.locator("[data-target='drill:target']").bounding_box()
        page.mouse.move(100, 100)
        time.sleep(1)
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=20)
        page.mouse.down()
        page.mouse.up()
        found = segments(as_raw(session.finish()))
        inputs, targets = found["reaches"][-1][-1]
        self.assertEqual(targets[-1], 1.0)
        self.assertAlmostEqual(targets[1], 1.0, delta=0.05)
        self.assertGreater(inputs[1], 0)
        self.assertEqual(found["clicks"][-1][0][2:], [1.0, 0.0, 0.0])

    def test_a_drag_and_a_scroll_are_separated_from_clicks(self):
        session = self.session(chains="drill-drag", interrupt=0)
        session.begin()
        app = Driver(session)
        app.drag("drill:tile", "drill:slot")
        session.page.mouse.wheel(0, 120)
        time.sleep(0.2)
        session.page.mouse.wheel(0, -240)
        time.sleep(0.2)
        found = segments(as_raw(session.finish()))
        self.assertEqual(len(found["drags"]), 1)
        self.assertEqual(len(found["clicks"]), 1, "only the start button")
        self.assertEqual([row[1][1] for row in found["bursts"][0]], [0.25, -0.5])

    def test_training_writes_every_model_from_recorded_sessions(self):
        sessions = []
        for drill in ("drill-drag", "drill-click"):
            session = self.session(chains=drill, interrupt=0)
            session.begin()
            session.page.mouse.move(100, 100)
            session.page.mouse.move(900, 600, steps=30)
            sessions.append(str(as_raw(session.finish())))
        # the newest session is held out, and it is the only one with reading in it
        session = self.session(chains="drill-read", interrupt=0, trials=2)
        session.begin()
        SOLVERS["drill-read"](Driver(session))
        sessions.append(str(as_raw(session.wait_done())))
        output = Path(self.session(chains="drill-click").dir.name) / "trained.pt"
        arguments = f"--epochs 1 --min-updates 1 --output {output} {' '.join(sessions)}"
        command = ["make", "train", f"ARGS={arguments}"]
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        exported = json.loads(output.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(set(exported["models"]), {"pointer", "keys", *BEHAVIORS})
        self.assertNotEqual(exported["report"]["reading"]["history"][-1][0], 0.0, "reading trained on something")
        self.assertEqual(exported["report"]["modifier_clicks"]["history"][-1][0], 0.0, "too few to train on")
        self.assertTrue(all(0 <= x <= 1 and 0 <= y <= 1 for x, y in exported["entries"]), exported["entries"])
        self.assertTrue(exported["entries"])
        self.assertTrue(exported["desktop"]["gain_curve"])
        self.assertAlmostEqual(exported["desktop"]["pixels_per_count"], RAW_GAIN, delta=0.05)

    def test_a_shortcut_is_timed_from_its_modifier_and_a_capital_is_not_a_shortcut(self):
        def key(kind, t, name):
            return {"kind": kind, "t": t, "key": name, "repeat": False}

        events = [
            key("keydown", 0, "Control"), key("keydown", 300, "l"), key("keyup", 390, "l"),
            key("keyup", 500, "Control"), key("keydown", 900, "Shift"), key("keydown", 960, "A"),
            key("keyup", 1040, "A"), key("keyup", 1060, "Shift"),
        ]  # fmt: skip
        rows = chord_rows(events)
        self.assertEqual(len(rows), 1)
        inputs, targets = rows[0]
        self.assertEqual(inputs, [0.0, 1.0, 0.0, 0.0])
        self.assertEqual([round(math.expm1(value * 8)) for value in targets], [300, 90, 110])

    def test_where_the_hand_rested_is_a_share_of_the_screen_once_fullscreen(self):
        # the page starts in a window and logs that size, then the desktop grows to fill the screen
        events = [
            {"kind": "start", "t": 0, "width": 1265, "height": 1420},
            {"kind": "draw", "t": 1, "shown": [{"id": 1, "x": 0, "y": 0, "w": 1241, "h": 1372}]},
            {"kind": "draw", "t": 2, "shown": [{"id": 1, "x": 0, "y": 0, "w": 2560, "h": 1440}]},
            {"kind": "move", "t": 3, "x": 2400, "y": 720},
            {"kind": "step_start", "t": 4},
        ]  # fmt: skip
        self.assertEqual(entry_rows(events), [[0.9375, 0.5]])

    def test_mistakes_are_named_from_what_replaced_them(self):
        self.assertEqual(mistake_kind("r", "e", "b"), "neighbor")
        self.assertEqual(mistake_kind("t", "h", "t"), "doubled")
        self.assertEqual(mistake_kind("hte", "the", "x"), "swapped")
        self.assertEqual(mistake_kind("the", "the", "x"), "second_thought")


class DrillTest(Base):
    """drills repeat one kind of input, in varied places, to fill gaps in the data."""

    def presses(self, events, target):
        return [e for e in events if e["kind"] == "press" and e.get("target", "").startswith(target)]

    def test_each_drill_runs_its_trials_and_records_them(self):
        for drill, count in DRILLS.items():
            with self.subTest(drill=drill):
                limit = SHORT_TRIALS if drill in SLOW_DRILLS else 0
                events = ChainTest.play(self, drill, trials=limit)
                self.assertEqual(len([e for e in events if e["kind"] == "trial"]), limit or count)

    def test_click_targets_vary_and_stay_clear_of_the_panel(self):
        events = ChainTest.play(self, "drill-click")
        boxes = [e["rect"] for e in self.presses(events, "drill:target")]
        self.assertGreater(len({box["w"] for box in boxes}), 5)
        self.assertGreater(max(box["x"] for box in boxes) - min(box["x"] for box in boxes), 800)
        for box in boxes:
            inside = box["x"] + box["w"] > VIEWPORT["width"] - 480 and box["y"] < 420
            self.assertFalse(inside, box)

    def test_the_mixed_drill_shuffles_every_kind_together(self):
        orders = []
        for seed in (1, 2):
            events = ChainTest.play(self, "drill-mix", seed=seed, trials=MIX_TRIALS)
            orders.append([e["drill"] for e in events if e["kind"] == "trial"])
        self.assertGreater(len(set(orders[0])), 5)
        changes = sum(a != b for a, b in zip(orders[0], orders[0][1:], strict=False))
        self.assertGreater(changes, len(orders[0]) / 2)
        self.assertNotEqual(orders[0], orders[1])

    def test_a_mix_can_ask_for_more_of_some_kinds(self):
        session = self.session(chains="drill-mix", mix="drill-hold:2,drill-double:3")
        session.begin()
        SOLVERS["drill-mix"](Driver(session))
        events = ui_events(session.wait_done())
        kinds = Counter(e["drill"] for e in events if e["kind"] == "trial")
        self.assertEqual(kinds, {"drill-hold": 2, "drill-double": 3})

    def test_a_mix_with_more_typing_than_there_are_sentences_still_shows_one_each_time(self):
        session = self.session(chains="drill-mix", mix=f"drill-type:{SENTENCE_COUNT + 2}")
        session.begin()
        board = session.page.locator("#drill")
        for _ in range(SENTENCE_COUNT + 2):
            wanted = board.get_attribute("data-do")
            self.assertTrue(wanted and wanted != "undefined", wanted)
            DRILL_ACTIONS["drill-type"](Driver(session), wanted)
        trials = [e for e in ui_events(session.wait_done()) if e["kind"] == "trial_text"]
        self.assertEqual(len(trials), SENTENCE_COUNT + 2)

    def test_a_click_or_drag_with_keys_counts_only_with_them_held_and_trains_their_timing(self):
        session = self.session(chains="drill-modclick", interrupt=0, trials=SHORT_TRIALS)
        session.begin()
        board, app = session.page.locator("#drill"), Driver(session)
        if board.get_attribute("data-do").endswith("drag"):
            app.drag("drill:tile", "drill:slot")
        else:
            app.click("drill:target")
        self.assertEqual(board.get_attribute("data-trial"), "0")
        for _ in range(SHORT_TRIALS):
            DRILL_ACTIONS["drill-modclick"](app, board.get_attribute("data-do"))
        rows = segments(session.wait_done())["modifier_clicks"]
        self.assertEqual(len(rows), SHORT_TRIALS)
        self.assertTrue(all(lead >= 0 and lag >= 0 for _, (lead, lag) in rows), rows)

    def test_a_drill_board_never_opens_the_context_menu(self):
        session = self.session(chains="drill-click", interrupt=0)
        session.begin()
        for selector in ("#drill", "#drill [data-target]"):
            self.assertTrue(session.page.evaluate(CONTEXT_MENU, selector), selector)

    def test_a_passage_logs_where_each_word_is_as_it_appears(self):
        session = self.session(chains="drill-read", interrupt=0, trials=SHORT_TRIALS)
        session.begin()
        for _ in range(SHORT_TRIALS):
            session.page.locator("[data-target='drill:done']").click()
        events = ui_events(session.wait_done())
        layouts = [e for e in events if e["kind"] == "read_layout"]
        reads = [e for e in events if e["kind"] == "trial_read"]
        self.assertEqual(len(layouts), SHORT_TRIALS)
        for layout, read in zip(layouts, reads, strict=True):
            self.assertLess(layout["t"], read["t"])
            self.assertEqual(len(layout["words"]), read["words"])
            lines = layout["lines"]
            for word in layout["words"]:
                line = lines[word["line"]]
                self.assertTrue(line["y"] <= word["y"] + word["h"] / 2 <= line["y"] + line["h"], (word, line))

    def test_done_is_never_drawn_over_the_passage(self):
        for seed in range(1, 5):
            session = self.session(chains="drill-read", interrupt=0, seed=seed)
            session.begin()
            page = session.page
            for _ in range(DRILLS["drill-read"]):
                text = page.locator("#drill .drill-passage").bounding_box()
                done = page.locator("[data-target='drill:done']")
                box = done.bounding_box()
                apart = (
                    box["x"] >= text["x"] + text["width"] or box["x"] + box["width"] <= text["x"]
                    or box["y"] >= text["y"] + text["height"] or box["y"] + box["height"] <= text["y"]
                )  # fmt: skip
                self.assertTrue(apart, (seed, box, text))
                done.click()
            session.finish()

    def test_the_scarcest_behaviors_get_the_most_trials(self):
        plenty = {behavior: target * 10 for behavior, (_, target, _) in NEEDS.items()}
        self.assertEqual(plan_mix(plenty), {})
        mix = plan_mix({**plenty, "holds": 0, "doubles": NEEDS["doubles"][1] // 2})
        self.assertEqual(set(mix), {"drill-hold", "drill-double"})
        self.assertGreater(mix["drill-hold"], 0)
        self.assertLessEqual(sum(plan_mix({}).values()), MAX_MIX_TRIALS)

    def test_scrolling_in_a_mix_resumes_where_it_stopped(self):
        session = self.session(chains="drill-mix", interrupt=0)
        session.begin()
        app = Driver(session)
        board, pane, left = session.page.locator("#drill"), session.page.locator(".drill-pane"), None
        while left is None or board.get_attribute("data-kind") != "drill-scroll":
            kind, wanted = board.get_attribute("data-kind"), board.get_attribute("data-do")
            if kind == "drill-scroll":
                row = app.target(f"drill:row:{wanted}")
                row.scroll_into_view_if_needed()
                left = pane.evaluate("el => el.scrollTop")
            DRILL_ACTIONS[kind](app, wanted)
        self.assertEqual(pane.evaluate("el => el.scrollTop"), left)

    def hold_for(self, page, how, ms):
        if how == "key":
            page.keyboard.down("Space")
            time.sleep(ms / 1000)
            page.keyboard.up("Space")
            return
        box = page.locator("[data-target='drill:hold']").bounding_box()
        page.mouse.move(box["x"] + 5, box["y"] + 5)
        page.mouse.down()
        time.sleep(ms / 1000)
        page.mouse.up()

    def test_releasing_a_hold_before_it_turns_green_starts_it_over(self):
        session = self.session(chains="drill-hold", interrupt=0, trials=1)
        session.begin()
        page, board = session.page, session.page.locator("#drill")
        wanted = float(board.get_attribute("data-do"))
        self.hold_for(page, "mouse", wanted / 4)
        self.assertEqual(page.locator("#drill .drill-fill.ready").count(), 0)
        self.assertEqual(board.get_attribute("data-do"), str(int(wanted)))
        self.hold_for(page, "mouse", wanted + HOLD_LATE_MS)
        path = session.wait_done()
        events = ui_events(path)
        holds = [e for e in events if e["kind"] == "trial_hold"]
        self.assertEqual([e["early"] for e in holds], [True, False])
        self.assertEqual(len([e for e in events if e["kind"] == "trial"]), 1)
        self.assertEqual(len(segments(path)["clicks"]), 1, "only the start button, a held press is no click")

    def test_a_hold_records_how_close_the_release_was_to_its_cue(self):
        session = self.session(chains="drill-hold", interrupt=0, trials=SHORT_TRIALS)
        session.begin()
        page, board = session.page, session.page.locator("#drill")
        for _ in range(SHORT_TRIALS):
            how, wanted = board.get_attribute("data-how"), float(board.get_attribute("data-do"))
            self.hold_for(page, how, wanted + HOLD_LATE_MS)
        holds = [e for e in ui_events(session.wait_done()) if e["kind"] == "trial_hold"]
        self.assertEqual({e["how"] for e in holds}, {"mouse", "key"})
        for hold in holds:
            self.assertAlmostEqual(hold["held"], hold["wanted"] + HOLD_LATE_MS, delta=120)
            self.assertGreaterEqual(hold["wanted"], 5000)
            self.assertLessEqual(hold["wanted"], 10000)

    def test_a_wait_shows_done_only_once_the_page_has_loaded(self):
        session = self.session(chains="drill-wait", interrupt=0, trials=1)
        session.begin()
        page, board = session.page, session.page.locator("#drill")
        wanted = float(board.get_attribute("data-do"))
        self.assertTrue(MIN_WAIT_MS <= wanted <= MAX_WAIT_MS, wanted)
        self.assertEqual(page.locator("#drill .drill-passage").count(), 0, "nothing to read while waiting")
        done = page.locator("[data-target='drill:done']")
        self.assertFalse(done.is_visible())
        done.wait_for(state="visible", timeout=MAX_WAIT_MS + 2000)
        done.click()
        waits = [e for e in ui_events(session.wait_done()) if e["kind"] == "trial_wait"]
        self.assertEqual(len(waits), 1)
        self.assertGreaterEqual(waits[0]["waited"], wanted)

    def test_reading_records_the_passage_and_where_its_lines_are(self):
        session = self.session(chains="drill-read", interrupt=0)
        session.begin()
        page = session.page
        for _ in range(DRILLS["drill-read"]):
            page.locator("[data-target='drill:done']").click()
        reads = [e for e in ui_events(session.wait_done()) if e["kind"] == "trial_read"]
        self.assertEqual(len(reads), DRILLS["drill-read"])
        self.assertGreater(len({read["sentences"] for read in reads}), 2, "passages vary in length")
        for read in reads:
            self.assertTrue(MIN_SENTENCES <= read["sentences"] <= MAX_SENTENCES)
            self.assertGreater(read["words"], read["sentences"])
            self.assertGreater(read["read_ms"], 0)
            self.assertTrue(read["lines"])
            self.assertTrue(all(line["w"] > 0 and line["h"] > 0 for line in read["lines"]))

    def test_the_edit_drill_starts_with_a_mistake_and_the_caret_at_the_end(self):
        session = self.session(chains="drill-edit", interrupt=0)
        session.begin()
        page, board = session.page, session.page.locator("#drill")
        box = page.locator("[data-target='drill:fix']")
        wanted, shown = board.get_attribute("data-do"), box.input_value()
        self.assertEqual(len(wanted), len(shown))
        self.assertNotEqual(wanted, shown)
        self.assertEqual(box.evaluate("el => el.selectionStart"), len(shown))
        page.keyboard.press("Enter")
        self.assertEqual(board.get_attribute("data-do"), wanted, "a mistake must be fixed to move on")

    def test_clicking_the_wrong_row_does_not_count(self):
        session = self.session(chains="drill-scroll", interrupt=0)
        session.begin()
        wanted = session.page.locator("#drill").get_attribute("data-do")
        other = 1 if wanted != "1" else 2
        session.page.locator(f"[data-target='drill:row:{other}']").click()
        self.assertEqual(session.page.locator("#drill").get_attribute("data-do"), wanted)

    def test_a_missed_drop_repeats_the_drag(self):
        session = self.session(chains="drill-drag", interrupt=0)
        session.begin()
        tile = session.page.locator("[data-target='drill:tile']").bounding_box()
        session.page.mouse.move(tile["x"] + 5, tile["y"] + 5)
        session.page.mouse.down()
        session.page.mouse.move(tile["x"] + 5, tile["y"] + 60, steps=4)
        session.page.mouse.up()
        trials = session.page.evaluate("document.querySelectorAll('[data-target=\"drill:tile\"]').length")
        self.assertEqual(trials, 1)
        self.assertEqual(session.page.locator("#drill").count(), 1)

    def test_ordinary_sessions_never_include_a_drill(self):
        session = self.session()
        session.page.goto(session.url)
        session.page.click("[data-target=begin]")
        session.page.wait_for_selector("#brief")
        self.assertNotIn("drill", session.page.locator("#brief").get_attribute("data-chain"))


class ChainTest(Base):
    """every chain must be solvable through the app's real controls."""

    def play(self, chain, seed=SEED, trials=0):
        session = self.session(chains=chain, seed=seed, trials=trials)
        session.begin()
        SOLVERS[chain](Driver(session))
        events = ui_events(session.wait_done())
        steps = {event["step"] for event in events if event["kind"] == "step_start"}
        self.assertEqual({event["step"] for event in events if event["kind"] == "step_done"}, steps)
        self.assertNotIn("step_skip", {event["kind"] for event in events})
        self.assertEqual(session.errors, [])
        return events

    def test_every_chain_has_a_solver(self):
        self.assertEqual(set(SOLVERS), CHAINS | set(DRILLS))

    def test_order(self):
        self.play("order")

    def test_research(self):
        self.play("research")

    def test_invoice(self):
        self.play("invoice")

    def test_triage(self):
        self.play("triage")

    def test_deploy(self):
        self.play("deploy")

    def test_codefix(self):
        self.play("codefix")

    def test_tidy(self):
        self.play("tidy")

    def test_compare(self):
        self.play("compare")

    def test_sheet(self):
        self.play("sheet")

    def test_scroll(self):
        self.play("scroll")

    def test_sort(self):
        self.play("sort")

    def test_transcribe(self):
        self.play("transcribe")


class WatchTest(Base):
    def test_watching_is_read_only(self):
        with tempfile.TemporaryDirectory() as base:
            command = [
                sys.executable, "-m", "libhuman.autoplay", "--no-window", "--speed", "25", "--model", HEURISTIC,
                "--chains", "tidy", "--data-dir", str(Path(base) / "played"), "--interrupt-delay", "0",
            ]  # fmt: skip
            process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True)
            self.addCleanup(process.kill)
            url = next(found.group(1) for line in process.stdout if (found := re.search(r"watch: (\S+)", line)))
            page = urllib.request.urlopen(url, timeout=5).read().decode()
            self.assertIn("<img", page)
            for forbidden in ("<script", "<input", "<button", "<form"):
                self.assertNotIn(forbidden, page)
            with urllib.request.urlopen(f"{url}stream", timeout=20) as stream:
                self.assertIn("multipart/x-mixed-replace", stream.headers["Content-Type"])
                self.assertEqual(stream.read(2048).count(b"\xff\xd8"), 1)
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(urllib.request.Request(url, data=b"x", method="POST"), timeout=5)
            self.assertEqual(caught.exception.code, 501)
            self.assertEqual(process.wait(120), 0)
            events = ui_events(max((Path(base) / "played").glob("*/session.json")).parent)
        kinds = {event["kind"] for event in events}
        self.assertNotIn("keyboard_lock", kinds)
        self.assertNotIn("fullscreen", kinds)
        # the drawn pointer is only for the person watching, and real sessions have none
        boxes = [(box["w"], box["h"]) for event in events if event["kind"] == "draw" for box in event["shown"]]
        self.assertNotIn(CURSOR_BOX, boxes)


class ModelTest(Base):
    def test_the_player_tells_the_model_when_the_step_changed(self):
        session = self.session(chains="tidy", interrupt=0)
        session.begin()
        app = HumanApp(session.page, from_export(HAND_TUNED, SEED), speed=50)
        seen = [app.begin(), app.begin()]
        session.page.keyboard.press("Control+Alt+s")
        session.page.wait_for_function("document.querySelectorAll('#checklist .done').length === 1")
        seen.append(app.begin())
        self.assertEqual([pace["new_step"] for pace in seen], [True, False, True])
        self.assertGreater(seen[2]["shown"], 0)

    def test_the_player_counts_what_was_drawn_since_the_last_action_as_training_does(self):
        session = self.session(chains="tidy", interrupt=0)
        session.begin()
        app = HumanApp(session.page, from_export(HAND_TUNED, SEED), speed=50)
        seen = [app.begin()]
        session.page.evaluate("document.querySelector('#checklist').style.translate = '7px 0'")
        session.page.wait_for_timeout(200)
        seen.append(app.begin())
        session.page.keyboard.press("Shift")
        session.page.evaluate("document.querySelector('#checklist').style.translate = '0 0'")
        session.page.wait_for_timeout(200)
        seen.append(app.begin())
        shown = [pace["shown"] for pace in seen]
        moved = session.page.evaluate("document.querySelectorAll('#checklist, #checklist *').length")
        self.assertGreaterEqual(shown[1], moved)
        self.assertGreaterEqual(shown[2], moved)
        self.assertLess(shown[2], shown[1] + moved)

    def test_the_player_says_how_long_it_has_been_idle_in_the_models_time(self):
        session = self.session(chains="drill-scroll", interrupt=0, trials=2)
        session.begin()
        app = HumanApp(session.page, from_export(HAND_TUNED, SEED), speed=50)
        board = session.page.locator("#drill")
        app.click(f"drill:row:{board.get_attribute('data-do')}")
        session.page.wait_for_timeout(IDLE_WAIT_MS)
        pace = app.begin()
        self.assertGreaterEqual(pace["idle_ms"], IDLE_WAIT_MS * 50)
        self.assertTrue(pace["new_step"])

    def test_a_path_plays_in_its_planned_time_and_ends_where_it_should(self):
        session = self.session(chains="drill-click", interrupt=0)
        session.begin()
        app = HumanApp(session.page, from_export(HAND_TUNED, SEED))
        points = [(8.0, 100 + index * 5, 200) for index in range(100)]
        started = time.monotonic()
        app.follow(points)
        spent = time.monotonic() - started
        self.assertGreater(spent, 0.7)
        self.assertLess(spent, 1.1)
        self.assertEqual((app.x, app.y), (595, 200))

    def test_a_model_plays_a_short_mixed_drill_and_each_kind_is_recorded(self):
        with tempfile.TemporaryDirectory() as base:
            data = Path(base) / "played"
            play = [
                sys.executable, "-m", "libhuman.autoplay", "--no-window", "--speed", "25", "--model", HEURISTIC,
                "--chains", "drill-mix", "--trials", "40", "--data-dir", str(data), "--seed", str(SEED),
            ]  # fmt: skip
            subprocess.run(play, cwd=ROOT, check=True, stdout=subprocess.DEVNULL, timeout=170)
            events = ui_events(max(data.glob("*/session.json")).parent)
        trials = [e for e in events if e["kind"] == "trial"]
        self.assertEqual(len(trials), 40)
        self.assertGreater(len({e["drill"] for e in trials}), 5)
        self.assertEqual(len([e for e in events if e["kind"] == "chain_end"]), 1)

    def test_a_model_holds_and_edits_through_a_drill(self):
        with tempfile.TemporaryDirectory() as base:
            data = Path(base) / "played"
            play = [
                sys.executable, "-m", "libhuman.autoplay", "--no-window", "--speed", "25", "--model", HEURISTIC,
                "--chains", "drill-hold,drill-edit", "--trials", "4", "--data-dir", str(data), "--seed", str(SEED),
            ]  # fmt: skip
            # holds play in real time, and one let go early starts over
            subprocess.run(play, cwd=ROOT, check=True, stdout=subprocess.DEVNULL, timeout=HOLD_PLAY_S)
            events = ui_events(max(data.glob("*/session.json")).parent)
        self.assertEqual(len([e for e in events if e["kind"] == "trial_hold" and not e["early"]]), 4)
        self.assertEqual(len([e for e in events if e["kind"] == "chain_end"]), 2)

    def test_a_trained_model_plays_chains_through_interruptions(self):
        with tempfile.TemporaryDirectory() as base:
            model = Path(base) / "trained.json"
            model.write_text(json.dumps(random_export()), encoding="utf-8")
            data = Path(base) / "played"
            play = [
                sys.executable, "-m", "libhuman.autoplay", "--no-window", "--speed", "25", "--model", str(model),
                "--chains", "tidy,scroll", "--data-dir", str(data), "--interrupt-delay", "1", "--seed", str(SEED),
            ]  # fmt: skip
            subprocess.run(play, cwd=ROOT, check=True, stdout=subprocess.DEVNULL, timeout=150)
            events = ui_events(max(data.glob("*/session.json")).parent)
        kinds = {event["kind"] for event in events}
        self.assertEqual(
            {(e["chain"], e["step"]) for e in events if e["kind"] == "step_start"},
            {(e["chain"], e["step"]) for e in events if e["kind"] == "step_done"},
        )
        self.assertNotIn("step_skip", kinds)
        self.assertLessEqual({"move", "wheel", "press", "keydown", "interrupt_start"}, kinds)
        self.assertEqual(len([e for e in events if e["kind"] == "chain_end"]), 2)


SLOW_SNAPSHOT_MS = 200
SLOW_SNAPSHOT = f"""() => {{
  const real = Element.prototype.getBoundingClientRect;
  let slow = true;
  Element.prototype.getBoundingClientRect = function () {{
    if (slow) {{
      slow = false;
      const until = performance.now() + {SLOW_SNAPSHOT_MS};
      while (performance.now() < until);
    }}
    return real.call(this);
  }};
  const added = Object.assign(document.createElement('p'), {{textContent: 'added'}});
  added.style.cssText = 'position:fixed;top:100px;left:100px;z-index:9999';
  document.body.append(added);
}}"""


class ElementTest(Base):
    def elements(self, events):
        return {event["id"]: event for event in events if event["kind"] == "element"}

    def boxes(self, events):
        """return each element's latest box, the way a replay would rebuild the screen."""
        current = {}
        for event in events:
            if event["kind"] == "draw":
                current.update({box["id"]: box for box in event["shown"]})
                for gone in event["gone"]:
                    current.pop(gone, None)
        return current

    def test_text_is_tracked_with_its_position(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.go("wiki.example/kestrel-point-lighthouse")
        app.page.wait_for_selector(".wiki h1")
        time.sleep(GATE_SETTLE_S)
        events = ui_events(session.finish())
        heading = next(
            e
            for e in self.elements(events).values()
            if e.get("text") == "Kestrel Point Lighthouse" and e["tag"] == "h1"
        )
        box = self.boxes(events)[heading["id"]]
        self.assertEqual(len(box["lines"]), 1)
        self.assertGreater(box["lines"][0][2], 10)
        self.assertLess(box["lines"][0][2], box["w"])

    def test_wrapped_text_has_one_box_per_line(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.go("wiki.example/kestrel-point-lighthouse")
        app.page.wait_for_selector(".wiki section p")
        time.sleep(GATE_SETTLE_S)
        events = ui_events(session.finish())
        boxes = self.boxes(events)
        paragraphs = [e for e in self.elements(events).values() if e["tag"] == "p" and e["id"] in boxes]
        self.assertGreater(max(len(boxes[e["id"]].get("lines", [])) for e in paragraphs), 1)

    def test_field_values_are_tracked(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.target("dock:notes").click()
        app.target("notes:text").click()
        session.page.keyboard.type("hello")
        time.sleep(GATE_SETTLE_S)
        events = ui_events(session.finish())
        self.assertIn("hello", [e.get("text") for e in events if e["kind"] == "element" and e["tag"] == "textarea"])

    def test_removed_elements_are_reported_gone(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.go("shop.example")
        time.sleep(GATE_SETTLE_S)
        app.go("bank.example")
        time.sleep(GATE_SETTLE_S)
        events = ui_events(session.finish())
        shop = next(e for e in self.elements(events).values() if e.get("text") == "Supply Depot")
        self.assertNotIn(shop["id"], self.boxes(events))

    def test_covered_elements_are_marked_not_visible(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.target("dock:notes").click()
        session.page.evaluate("libhuman.desktop.windows[0].place(100, 100, 600, 400)")
        app.target("dock:terminal").click()
        session.page.evaluate("libhuman.desktop.windows[1].place(100, 100, 600, 400)")
        time.sleep(GATE_SETTLE_S)
        events = ui_events(session.finish())
        save = next(e for e in self.elements(events).values() if e.get("target") == "notes:save")
        self.assertEqual(self.boxes(events)[save["id"]]["visible"], False)

    def test_draw_time_is_when_the_snapshot_began(self):
        session = self.session()
        session.begin()
        session.page.evaluate(SLOW_SNAPSHOT)
        time.sleep(GATE_SETTLE_S)
        events = ui_events(session.finish())
        draw = next(e for e in events if e["kind"] == "draw" and e["ms"] >= SLOW_SNAPSHOT_MS / 2)
        added = next(e for e in events if e["kind"] == "element" and e.get("text") == "added")
        self.assertLess(draw["t"], added["t"])

    def test_presses_name_the_element_they_landed_on(self):
        session = self.session()
        session.begin()
        app = Driver(session)
        app.target("dock:notes").click()
        time.sleep(GATE_SETTLE_S)
        events = ui_events(session.finish())
        press = next(e for e in events if e["kind"] == "press" and e.get("target") == "dock:notes")
        self.assertEqual(self.elements(events)[press["id"]].get("target"), "dock:notes")


class VideoTest(Base):
    def test_video_keeps_recording_past_large_chunks(self):
        session = self.session(video=True)
        session.begin()
        session.page.evaluate(NOISE)
        time.sleep(5)
        path = session.finish()
        self.assertGreater((path / "video.webm").stat().st_size, MIN_NOISY_VIDEO_BYTES)


if __name__ == "__main__":
    unittest.main()
