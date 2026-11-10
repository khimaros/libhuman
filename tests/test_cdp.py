"""end-to-end tests of human-cdp: playwright drives chromium through the proxy, and a page records
the input that reaches it, which must be trusted and timed as a hand makes it.
"""

import json
import math
import os
import shutil
import socket
import statistics
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from itertools import pairwise
from pathlib import Path

from playwright.sync_api import sync_playwright

from libhuman.autoplay import find_chromium

ROOT = Path(__file__).resolve().parent.parent
PROXY = ROOT / "target" / "release" / "human-cdp"
START_TIMEOUT_S = 15
MIN_MOVES = 5
MIN_HOLD_MS = 40
MIN_KEY_GAP_MS = 30
MIN_WHEELS = 3
TYPED = "hello"
# the user's held presses moved within a few seconds, a still between bursts running 604 ms at the
# median and 2.5 s at p90
HELD_S = 4.0
NEAR_PX = 40
# the user let go of a hold no sooner than 283 ms after its cue turned green
CUED_HOLD_S, MIN_CUE_REACTION_MS = 1.5, 280
CAPITALIZED = "Hello World"
X_SCREEN, FIRST_DISPLAY, WARPED, SETTLE_S = (1280, 800), 90, (60, 700), 0.3
X_QUERY_POINTER, X_WARP_POINTER = 38, 41
# a person moving the pointer for a second, well short of the proxy's 2 s of quiet
PERSON_S, PERSON_STEP_S, PERSON_POINTS = 1.0, 0.05, [(200, 600), (900, 200), (500, 500)]
FILLED = "The order ships at noon."
OLD_TEXT = "draft"
PAGE = """<title>cdp</title>
<input id=box style="position:absolute;left:100px;top:100px;width:300px;height:30px">
<button id=go style="position:absolute;left:600px;top:400px;width:120px;height:40px">go</button>
<div style="height:4000px"></div>
<script>
window.log = [];
for (const kind of ["mousemove", "mousedown", "mouseup", "keydown", "keyup", "wheel"]) {
  document.addEventListener(kind, (e) => log.push({type: e.type, t: performance.now(),
    trusted: e.isTrusted, ctrl: e.ctrlKey, key: e.key || "", target: e.target.id, x: e.clientX,
    y: e.clientY}), true);
}
</script>"""


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_for_port(port, process):
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{process.args[0]} exited with {process.returncode}")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"nothing listened on {port}")


def index(log, kind, key=None):
    return next(at for at, event in enumerate(log) if event["type"] == kind and key in (None, event["key"]))


class XClient:
    """just enough of the X protocol to see and move a test display's pointer, as a person at it
    would, with nothing beyond the standard library.
    """

    def __init__(self, display):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(f"/tmp/.X11-unix/X{display}")
        self.sock.sendall(struct.pack("<cxHHHHxx", b"l", 11, 0, 0, 0))
        head = self.read(8)
        if head[0] != 1:
            raise RuntimeError("the X server refused the connection")
        body = self.read(struct.unpack_from("<H", head, 6)[0] * 4)
        vendor, formats = struct.unpack_from("<H", body, 16)[0], body[21]
        self.root = struct.unpack_from("<I", body, 32 + (vendor + 3) // 4 * 4 + formats * 8)[0]

    def read(self, size):
        data = b""
        while len(data) < size:
            data += self.sock.recv(size - len(data))
        return data

    def pointer(self):
        self.sock.sendall(struct.pack("<BxHI", X_QUERY_POINTER, 2, self.root))
        return struct.unpack_from("<hh", self.read(32), 16)

    def warp(self, x, y):
        self.sock.sendall(struct.pack("<BxHIIhhHHhh", X_WARP_POINTER, 6, 0, self.root, 0, 0, 0, 0, x, y))
        self.pointer()

    def close(self):
        self.sock.close()


class Rig:
    """a browser with the proxy in front of it, and playwright connected through the proxy."""

    def __init__(self, browser_args, proxy_args=(), env=None):
        self.playwright = sync_playwright().start()
        self.profile = tempfile.TemporaryDirectory()
        browser_port, proxy_port = free_port(), free_port()
        self.chromium = subprocess.Popen(
            [str(find_chromium(self.playwright)), *browser_args, f"--remote-debugging-port={browser_port}",
             f"--user-data-dir={self.profile.name}", "--no-first-run", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
        )  # fmt: skip
        wait_for_port(browser_port, self.chromium)
        self.proxy = subprocess.Popen(
            [PROXY, "--listen", f"127.0.0.1:{proxy_port}", "--upstream", f"127.0.0.1:{browser_port}",
             "--model", "heuristic", "--seed", "7", *proxy_args],
            stderr=subprocess.DEVNULL,
        )  # fmt: skip
        wait_for_port(proxy_port, self.proxy)
        self.browser = self.playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{proxy_port}")

    def close(self):
        self.browser.close()
        for process in (self.proxy, self.chromium):
            process.terminate()
            process.wait()
        self.playwright.stop()
        self.profile.cleanup()


class ProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rig = Rig(["--headless=new"])
        cls.browser = cls.rig.browser

    @classmethod
    def tearDownClass(cls):
        cls.rig.close()

    def setUp(self):
        self.page = self.browser.contexts[0].new_page()
        self.page.set_content(PAGE)

    def tearDown(self):
        self.page.close()

    def log(self):
        return self.page.evaluate("log")

    def test_a_click_arrives_after_a_reach_and_is_held_like_a_finger(self):
        self.page.click("#go")
        log = self.log()
        down, up = index(log, "mousedown"), index(log, "mouseup")
        self.assertGreaterEqual(sum(event["type"] == "mousemove" for event in log[:down]), MIN_MOVES)
        self.assertEqual(log[down]["target"], "go")
        self.assertGreaterEqual(log[up]["t"] - log[down]["t"], MIN_HOLD_MS)
        self.assertTrue(all(event["trusted"] for event in log))

    def test_a_modified_click_holds_its_key_around_the_press(self):
        self.page.click("#go", modifiers=["Control"])
        log = self.log()
        down, up = index(log, "mousedown"), index(log, "mouseup")
        self.assertLess(index(log, "keydown", "Control"), down)
        self.assertGreater(index(log, "keyup", "Control"), up)
        self.assertTrue(log[down]["ctrl"])

    def test_typed_keys_keep_a_typing_tempo_and_end_with_the_text(self):
        self.page.click("#box")
        self.page.keyboard.type(TYPED)
        self.assertEqual(self.page.input_value("#box"), TYPED)
        times = [event["t"] for event in self.log() if event["type"] == "keydown" and event["key"] != "Backspace"]
        gaps = [b - a for a, b in pairwise(times)]
        self.assertGreater(statistics.median(gaps), MIN_KEY_GAP_MS)

    def test_keys_sent_with_their_own_char_events_arrive_once_each(self):
        self.page.click("#box")
        session = self.page.context.new_cdp_session(self.page)
        for letter in TYPED:
            code = f"Key{letter.upper()}"
            session.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": letter, "code": code})
            session.send("Input.dispatchKeyEvent", {"type": "char", "text": letter, "key": letter, "code": code})
            session.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": letter, "code": code})
        session.detach()
        self.assertEqual(self.page.input_value("#box"), TYPED)

    def test_a_fill_is_typed_and_ends_with_exactly_the_text(self):
        self.page.fill("#box", FILLED)
        self.assertEqual(self.page.input_value("#box"), FILLED)
        self.assertTrue(any(event["type"] == "keydown" for event in self.log()))

    def test_a_fill_into_a_field_the_hand_never_clicked_reaches_and_clicks_it_first(self):
        self.page.fill("#box", FILLED)
        log = self.log()
        down = index(log, "mousedown")
        self.assertEqual(log[down]["target"], "box")
        self.assertLess(down, index(log, "keydown"))
        self.assertEqual(self.page.input_value("#box"), FILLED)

    def test_a_fill_over_old_text_selects_it_all_as_the_user_does_then_types(self):
        self.page.fill("#box", OLD_TEXT)
        self.page.evaluate("log.length = 0")
        self.page.fill("#box", FILLED)
        log = self.log()
        self.assertFalse(any(event["type"] == "mousedown" for event in log))
        chord = index(log, "keydown", "a")
        self.assertTrue(log[chord]["ctrl"])
        self.assertEqual(index(log, "keydown"), index(log, "keydown", "Control"))
        self.assertEqual(self.page.input_value("#box"), FILLED)

    def test_a_scroll_turns_the_wheel_notch_by_notch(self):
        self.page.mouse.move(300, 300)
        self.page.mouse.wheel(0, 500)
        self.assertGreaterEqual(sum(event["type"] == "wheel" for event in self.log()), MIN_WHEELS)

    def test_everything_else_passes_through(self):
        self.assertEqual(self.page.title(), "cdp")
        self.assertEqual(self.page.evaluate("1 + 1"), 2)

    def test_every_page_shares_one_hand_that_starts_where_the_last_page_left_it(self):
        self.page.click("#go")
        pressed = next(event for event in self.log() if event["type"] == "mousedown")
        other = self.browser.contexts[0].new_page()
        other.set_content(PAGE)
        other.click("#box")
        first = next(event for event in other.evaluate("log") if event["type"] == "mousemove")
        other.close()
        self.assertLess(math.dist((first["x"], first["y"]), (pressed["x"], pressed["y"])), NEAR_PX)

    def test_a_press_the_client_holds_open_wavers_until_it_lets_go(self):
        self.page.hover("#go")
        self.page.mouse.down()
        time.sleep(HELD_S)
        self.page.mouse.up()
        log = self.log()
        down, up = index(log, "mousedown"), index(log, "mouseup")
        self.assertTrue(any(event["type"] == "mousemove" for event in log[down:up]))

    def test_letting_go_of_a_long_hold_comes_a_reaction_after_the_client_says_so(self):
        self.page.hover("#go")
        self.page.mouse.down()
        time.sleep(CUED_HOLD_S)
        asked = self.page.evaluate("performance.now()")
        self.page.mouse.up()
        log = self.log()
        self.assertGreaterEqual(log[index(log, "mouseup")]["t"] - asked, MIN_CUE_REACTION_MS)


@unittest.skipUnless(shutil.which("Xvfb"), "needs Xvfb")
class X11Test(unittest.TestCase):
    """the proxy plays input as X events on a display of the test's own, never the desktop of
    whoever runs the tests.
    """

    @classmethod
    def setUpClass(cls):
        cls.display = free_display()
        cls.xvfb = subprocess.Popen(
            ["Xvfb", f":{cls.display}", "-screen", "0", f"{X_SCREEN[0]}x{X_SCREEN[1]}x24", "-nolisten", "tcp", "-ac"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        deadline = time.monotonic() + START_TIMEOUT_S
        while not Path(f"/tmp/.X11-unix/X{cls.display}").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        # chrome picks wayland over X whenever it can, which would put it on the desktop
        env = {name: value for name, value in os.environ.items() if name != "WAYLAND_DISPLAY"}
        env["DISPLAY"] = f":{cls.display}"
        cls.rig = Rig(
            ["--ozone-platform=x11", "--window-position=0,0", f"--window-size={X_SCREEN[0]},{X_SCREEN[1]}"],
            ["--output", "x11", "--display", f":{cls.display}"],
            env,
        )
        cls.x = XClient(cls.display)

    @classmethod
    def tearDownClass(cls):
        cls.x.close()
        cls.rig.close()
        cls.xvfb.terminate()
        cls.xvfb.wait()

    def setUp(self):
        self.page = self.rig.browser.contexts[0].pages[0]
        self.page.set_content(PAGE)

    def log(self):
        return self.page.evaluate("log")

    def on_screen(self, selector):
        box = self.page.locator(selector).bounding_box()
        left, top = self.page.evaluate("[screenX + (outerWidth - innerWidth) / 2, screenY + outerHeight - innerHeight]")
        return left + box["x"], top + box["y"], box["width"], box["height"]

    def test_a_click_moves_the_displays_own_pointer_onto_its_target(self):
        self.page.click("#go")
        log = self.log()
        self.assertEqual(log[index(log, "mousedown")]["target"], "go")
        left, top, width, height = self.on_screen("#go")
        x, y = self.x.pointer()
        self.assertTrue(left <= x <= left + width and top <= y <= top + height, (x, y))

    def test_a_reach_starts_from_wherever_a_person_left_the_pointer(self):
        self.page.click("#go")
        self.x.warp(*WARPED)
        time.sleep(SETTLE_S)
        self.page.evaluate("log.length = 0")
        self.page.click("#box")
        first = next(event for event in self.log() if event["type"] == "mousemove")
        left, top, _, _ = self.on_screen("body")
        self.assertLess(math.dist((first["x"] + left, first["y"] + top), WARPED), NEAR_PX)

    def test_typed_keys_reach_the_page_as_x_keys_with_shift_for_capitals(self):
        self.page.click("#box")
        self.page.keyboard.type(CAPITALIZED)
        self.assertEqual(self.page.input_value("#box"), CAPITALIZED)

    def test_a_scroll_turns_the_displays_wheel(self):
        self.page.mouse.move(300, 300)
        self.page.mouse.wheel(0, 500)
        self.assertGreaterEqual(sum(event["type"] == "wheel" for event in self.log()), MIN_WHEELS)

    def person(self):
        """starts a person moving the pointer about for a while, on a connection of their own."""

        def wander():
            person = XClient(self.display)
            for step in range(int(PERSON_S / PERSON_STEP_S)):
                person.warp(*PERSON_POINTS[step % len(PERSON_POINTS)])
                time.sleep(PERSON_STEP_S)
            person.close()
            done.append(time.monotonic())

        done = []
        mover = threading.Thread(target=wander)
        mover.start()
        self.addCleanup(mover.join)
        return mover, done

    def test_a_click_a_person_interrupts_waits_for_them_then_lands_once(self):
        mover, done = self.person()
        self.page.click("#go")
        mover.join()
        log = self.log()
        downs = [event for event in log if event["type"] == "mousedown"]
        self.assertEqual([event["target"] for event in downs], ["go"])
        self.assertEqual(sum(event["type"] == "mouseup" for event in log), 1)
        now_ms, now_s = self.page.evaluate("performance.now()"), time.monotonic()
        self.assertGreater(downs[0]["t"], now_ms - (now_s - done[0]) * 1000)

    def test_a_held_press_a_person_interrupts_lands_once(self):
        self.page.hover("#go")
        self.page.mouse.down()
        mover, _ = self.person()
        mover.join()
        self.page.mouse.up()
        log = self.log()
        self.assertEqual(sum(event["type"] == "mousedown" for event in log), 1)
        self.assertEqual(sum(event["type"] == "mouseup" for event in log), 1)


class PipeTest(unittest.TestCase):
    """chrome reached only through its own pipe, with no port open, the proxy answering the
    `/json` listings itself. chrome reads commands on fd 3 and answers on fd 4, where bash moves the
    pipe's ends, since dash takes no fd past 9.
    """

    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.profile = tempfile.TemporaryDirectory()
        to_chrome, from_chrome = os.pipe(), os.pipe()
        ends = f"3<&{to_chrome[0]} 4>&{from_chrome[1]}"
        cls.chromium = subprocess.Popen(
            ["bash", "-c", f'exec "$@" {ends}', "bash", str(find_chromium(cls.playwright)), "--headless=new",
             "--remote-debugging-pipe", f"--user-data-dir={cls.profile.name}", "--no-first-run", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=(to_chrome[0], from_chrome[1]),
        )  # fmt: skip
        port = free_port()
        cls.proxy = subprocess.Popen(
            [PROXY, "--listen", f"127.0.0.1:{port}", "--pipe", f"{from_chrome[0]},{to_chrome[1]}",
             "--model", "heuristic", "--seed", "7"],
            stderr=subprocess.DEVNULL, pass_fds=(from_chrome[0], to_chrome[1]),
        )  # fmt: skip
        for fd in (*to_chrome, *from_chrome):
            os.close(fd)
        wait_for_port(port, cls.proxy)
        cls.port = port

    @classmethod
    def tearDownClass(cls):
        for process in (cls.proxy, cls.chromium):
            process.terminate()
            process.wait()
        cls.playwright.stop()
        cls.profile.cleanup()

    def connect(self):
        browser = self.playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{self.port}")
        self.addCleanup(browser.close)
        return browser

    def titles(self, browser):
        return [page.title() for context in browser.contexts for page in context.pages]

    def test_a_click_plays_through_the_pipe(self):
        page = self.connect().contexts[0].new_page()
        page.set_content(PAGE)
        page.click("#go")
        log = page.evaluate("log")
        self.assertEqual(log[index(log, "mousedown")]["target"], "go")
        self.assertEqual(page.title(), "cdp")
        page.close()

    def test_each_client_after_another_finds_the_pages(self):
        first = self.connect()
        page = first.contexts[0].new_page()
        page.set_content(PAGE)
        first.close()
        for _ in range(2):
            later = self.connect()
            self.assertIn("cdp", self.titles(later))
            later.close()

    def test_clients_at_once_each_find_the_pages(self):
        first, second = self.connect(), self.connect()
        page = first.contexts[0].new_page()
        page.set_content(PAGE)
        third = self.connect()
        for browser in (second, third):
            self.assertIn("cdp", self.titles(browser))

    def test_the_proxy_lists_the_pages_with_websockets_of_its_own(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list") as answer:
            pages = json.load(answer)
        self.assertTrue(pages)
        self.assertTrue(all(f"127.0.0.1:{self.port}/devtools/page/" in page["webSocketDebuggerUrl"] for page in pages))


def free_display():
    return next(n for n in range(FIRST_DISPLAY, FIRST_DISPLAY + 100) if not Path(f"/tmp/.X11-unix/X{n}").exists())


if __name__ == "__main__":
    unittest.main()
