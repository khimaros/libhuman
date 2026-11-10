"""watch the model work through the task chains on the simulated desktop.

the model runs in a headless browser and its screen is streamed to a window that takes no input, so
the user's mouse and keyboard stay free. this runs a normal capture session, so what it records can
be compared with real sessions.
"""

import argparse
import base64
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from libhuman.drive import HumanApp, Stopped
from libhuman.solvers import SOLVERS
from libhuman.trained import HEURISTIC, load_model
from libhuman.viewer import Viewer

ROOT = Path(__file__).resolve().parent.parent
CHROME_ENV = "LIBHUMAN_CHROME"
CHROME_NAMES = ("chromium", "chromium-browser", "google-chrome")
VIEWPORT = {"width": 2560, "height": 1440}
SCREENCAST = {"format": "jpeg", "quality": 70, "everyNthFrame": 1}
ACTION_TIMEOUT_MS = 30000
BRIEF_TIMEOUT_MS = 60000
EXIT_TIMEOUT_S = 20
TRAINED = ROOT / "data" / "trained.json"


def find_chromium(playwright) -> Path:
    """resolve a full chromium binary from env, playwright's cache, or PATH."""
    if override := os.environ.get(CHROME_ENV):
        return Path(override)
    expected = Path(playwright.chromium.executable_path)
    if expected.exists():
        return expected
    cache = expected.parents[2]
    tail = Path(*expected.parts[-2:])
    if cache.is_dir():
        for entry in sorted(cache.glob("chromium-*"), reverse=True):
            candidate = entry / tail
            if candidate.exists():
                return candidate
    for name in CHROME_NAMES:
        if found := shutil.which(name):
            return Path(found)
    return expected


def default_model() -> Path:
    return TRAINED if TRAINED.exists() else Path(HEURISTIC)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=default_model(), help="trained model file, or heuristic")
    parser.add_argument("--chains", default="order,tidy,scroll", help="comma separated chain ids")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data" / "autoplay")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--speed", type=float, default=1.0, help="above 1 runs faster than real time")
    parser.add_argument("--interrupt-delay", type=float, default=-1, help="seconds, -1 random, 0 off")
    parser.add_argument("--trials", type=int, default=0, help="most trials in a drill, 0 for all")
    parser.add_argument("--no-window", action="store_true", help="print the view url instead of opening it")
    return parser.parse_args()


def start_session(args: argparse.Namespace) -> tuple[subprocess.Popen, str]:
    command = [
        sys.executable, "-m", "capture.session", "--no-browser", "--watch", "--no-raw", "--data-dir", str(args.data_dir),
        "--chains", args.chains, "--interrupt-delay", str(args.interrupt_delay), "--trials", str(args.trials),
    ]  # fmt: skip
    if args.seed is not None:
        command += ["--seed", str(args.seed)]
    session = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True)
    for line in session.stdout:
        if found := re.search(r"url: (\S+)", line):
            return session, found.group(1)
    raise SystemExit("session printed no url")


def stream_screen(page, viewer: Viewer) -> None:
    """publish each frame the browser paints. a frame must be acknowledged before the next arrives."""
    cdp = page.context.new_cdp_session(page)

    def received(frame: dict) -> None:
        viewer.frames.publish(base64.b64decode(frame["data"]))
        try:
            cdp.send("Page.screencastFrameAck", {"sessionId": frame["sessionId"]})
        except PlaywrightError:
            viewer.frames.close()

    cdp.on("Page.screencastFrame", received)
    cdp.send("Page.startScreencast", SCREENCAST)


def play(app: HumanApp) -> None:
    """start each chain from its brief, until the session is complete."""
    page = app.page
    app.click("begin")
    while True:
        page.wait_for_selector("#brief,#complete", timeout=BRIEF_TIMEOUT_MS)
        if page.locator("#complete").count():
            return
        brief = page.locator("#brief")
        chain = brief.get_attribute("data-chain")
        print(f"playing {chain}", flush=True)
        app.wait(app.model.read_time(len(brief.inner_text().split())))
        app.click("brief:start")
        SOLVERS[chain](app)
        page.wait_for_selector("#checklist", state="detached", timeout=BRIEF_TIMEOUT_MS)


def main() -> None:
    args = parse_args()
    model = load_model(args.model, args.seed)
    print(f"model: {args.model.name}", flush=True)
    session, url = start_session(args)
    viewer = Viewer(window=not args.no_window)
    print(f"watch: {viewer.url}", flush=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=find_chromium(playwright))
        page = browser.new_page(viewport=VIEWPORT)
        page.set_default_timeout(ACTION_TIMEOUT_MS)
        page.goto(url)
        stream_screen(page, viewer)
        try:
            play(HumanApp(page, model, args.speed, stop=viewer.closed_by_user))
            print(f"finished {args.chains}", flush=True)
        except Stopped:
            print("window closed, stopping", flush=True)
            page.keyboard.press("Control+Alt+q")
        except Exception:
            page.keyboard.press("Control+Alt+q")
            raise
        finally:
            session.wait(EXIT_TIMEOUT_S)
            browser.close()
            viewer.close()


if __name__ == "__main__":
    main()
