"""run one capture session: serve the app, store its logs, and optionally record raw input."""

import argparse
import json
import mimetypes
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from capture.recorder import GATE_ROW, Gate, Recorder, find_devices

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
DEFAULT_DATA_DIR = ROOT / "data"
DEVICE_PATTERN = ""
# default mouse dpi; a session records it, as counts mean nothing without it
DEFAULT_DPI = 800
BROWSER = "google-chrome"
TITLE = "libhuman"
BROWSER_FLAGS = [
    "--ozone-platform-hint=auto",
    "--auto-accept-this-tab-capture",
    f"--auto-select-tab-capture-source-by-title={TITLE}",
    "--no-first-run",
    "--no-default-browser-check",
    "--password-store=basic",
    "--disable-features=Translate",
]
CHAIN_GROUPS = ["order,deploy,tidy,sheet,transcribe,scroll,sort", "research,invoice,triage,codefix,compare,scroll,sort"]
GATE_TIMEOUT_S = 0.5
MIN_FREE_BYTES = 10 * 1024**3
PROFILE_TRIES = 20
PROFILE_RETRY_S = 0.25
EV_KEY = 1
CLOCK_SAMPLE = 400
CLOCK_BIN_MS = 2
CLOCK_MATCH_MS = 6
GSETTINGS = {
    "mouse_accel_profile": "org.gnome.desktop.peripherals.mouse accel-profile",
    "mouse_speed": "org.gnome.desktop.peripherals.mouse speed",
}


class Session:
    """shared state between the http handler and the main thread."""

    def __init__(self, path: Path, token: str, video: bool):
        self.path, self.token = path, token
        self.gate = Gate(GATE_TIMEOUT_S)
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.began = False
        self.ui = (path / "ui.jsonl").open("w", encoding="utf-8")
        self.video = (path / "video.webm").open("wb") if video else None

    def add_ui(self, focused: bool, events: list[dict]) -> None:
        self.gate.report(focused)
        with self.lock:
            self.began = self.began or any(event["kind"] == "start" for event in events)
            self.ui.writelines(json.dumps(event, separators=(",", ":")) + "\n" for event in events)

    def add_video(self, chunk: bytes) -> None:
        with self.lock:
            if self.video:
                self.video.write(chunk)

    def close(self) -> None:
        with self.lock:
            self.ui.close()
            if self.video:
                self.video.close()


class Handler(BaseHTTPRequestHandler):
    """serve the app and accept its logs. only pages holding the token may touch the gate."""

    session: Session

    def log_message(self, format, *args):
        pass

    def reply(self, status: int, body: bytes = b"", kind: str = "text/plain") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        relative = urlsplit(self.path).path.lstrip("/") or "index.html"
        target = (APP_DIR / relative).resolve()
        if not target.is_relative_to(APP_DIR) or not target.is_file():
            return self.reply(404)
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.reply(200, target.read_bytes(), kind)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if not secrets.compare_digest(self.headers.get("X-Token", ""), self.session.token):
            return self.reply(403)
        route = urlsplit(self.path).path
        if route == "/ui":
            payload = json.loads(body)
            self.session.add_ui(payload["focused"], payload["events"])
        elif route == "/video":
            self.session.add_video(body)
        elif route == "/done":
            self.session.done.set()
        else:
            return self.reply(404)
        self.reply(204)


def estimate_clock(path: Path) -> dict:
    """find the offset from browser event time to evdev time, as both streams hold the presses.

    the most common difference between the two sets of presses is the true offset, and the
    median of the pairs that agree with it refines that.
    """
    presses = []
    with (path / "input.csv").open(encoding="ascii") as rows:
        next(rows)
        for row in rows:
            _, device, event_type, _, value = row.rstrip("\n").split(",")
            if device != GATE_ROW and int(event_type) == EV_KEY and int(value) == 1:
                presses.append(int(row.split(",", 1)[0]) / 1000)
    with (path / "ui.jsonl").open(encoding="utf-8") as lines:
        events = (json.loads(line) for line in lines)
        shown = [event["t"] for event in events if event["kind"] == "press"]
    if not presses or not shown:
        return {"matches": 0}
    pairs = [(a, b) for a in presses[:CLOCK_SAMPLE] for b in shown[:CLOCK_SAMPLE]]
    best = Counter(round((a - b) / CLOCK_BIN_MS) for a, b in pairs).most_common(1)[0][0] * CLOCK_BIN_MS
    near = sorted(a - b for a, b in pairs if abs(a - b - best) <= CLOCK_MATCH_MS)
    return {"matches": len(near), "evdev_minus_browser_ms": near[len(near) // 2], "spread_ms": near[-1] - near[0]}


def desktop_settings() -> dict:
    """note the pointer settings, since they decide how counts become pixels."""
    settings = {}
    for name, key in GSETTINGS.items():
        try:
            result = subprocess.run(["gsettings", "get", *key.split()], capture_output=True, text=True, check=False)
        except FileNotFoundError:
            return {}
        settings[name] = result.stdout.strip()
    return settings


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--video", action="store_true", help="also record the screen")
    parser.add_argument("--watch", action="store_true", help="autoplay: draw a cursor, leave the keyboard alone")
    parser.add_argument(
        "--no-raw", dest="raw", action="store_false", help="skip evdev input, which training needs for mouse counts"
    )
    parser.add_argument("--dpi", type=int, default=DEFAULT_DPI, help="the mouse's dpi, kept with the session")
    parser.add_argument(
        "--device-pattern",
        default=DEVICE_PATTERN,
        help="raw mode: regex of input device names (auto-detects mice and keyboards if empty)",
    )
    parser.add_argument("--input-device", type=Path, action="append", help="raw mode: record this node instead")
    parser.add_argument("--seed", type=int, help="layouts and task values, random if unset")
    parser.add_argument("--chains", default="", help="comma separated chain ids, next group if unset")
    parser.add_argument("--interrupt-delay", type=float, default=-1, help="seconds, -1 random, 0 off")
    parser.add_argument("--trials", type=int, default=0, help="most trials in a drill, 0 for all")
    parser.add_argument("--mix", default="", help="trials per drill in drill-mix, as drill-hold:12,drill-edit:8")
    parser.add_argument("--no-browser", action="store_true", help="print the url and wait")
    parser.add_argument("--browser", default=BROWSER, help="the browser to open the app in")
    return parser.parse_args()


def count_sessions(data_dir: Path) -> int:
    """count sessions that began, so an abandoned one does not skip a group of chains."""
    metas = (json.loads(path.read_text(encoding="utf-8")) for path in data_dir.glob("*/session.json"))
    return sum(1 for meta in metas if meta.get("began", True))


def pick_devices(args: argparse.Namespace) -> dict:
    """return the nodes a raw session records."""
    devices = {str(p): p for p in args.input_device} if args.input_device else find_devices(args.device_pattern)
    if not devices:
        reason = (
            f"no input device matches {args.device_pattern!r}"
            if args.device_pattern
            else "no mouse or keyboard input devices found"
        )
        raise SystemExit(reason)
    return devices


def start_browser(browser: str, url: str, profile: str) -> subprocess.Popen:
    command = [browser, f"--user-data-dir={profile}", *BROWSER_FLAGS, f"--app={url}"]
    return subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait(session: Session, browser: subprocess.Popen | None) -> None:
    """return when the app finishes, the browser closes, or a signal arrives."""
    signal.signal(signal.SIGTERM, lambda *_: session.done.set())
    signal.signal(signal.SIGINT, lambda *_: session.done.set())
    while not session.done.wait(0.2):
        if browser and browser.poll() is not None:
            break


def main() -> None:
    args = parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(args.data_dir).free < MIN_FREE_BYTES:
        raise SystemExit("less than 10 GiB free, refusing to start a session")
    devices = pick_devices(args) if args.raw else {}

    started = time.time()
    seed = secrets.randbelow(2**31) if args.seed is None else args.seed
    number = count_sessions(args.data_dir)
    chains = args.chains or CHAIN_GROUPS[number % len(CHAIN_GROUPS)]
    path = args.data_dir / time.strftime("%Y%m%d-%H%M%S", time.localtime(started))
    path.mkdir()
    token = secrets.token_urlsafe(24)
    session = Session(path, token, args.video)
    recorder = Recorder(devices, path / "input.csv", session.gate) if args.raw else None
    if recorder:
        recorder.start()

    handler = type("BoundHandler", (Handler,), {"session": session})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    query = (
        f"token={token}&seed={seed}&chains={chains}&interrupt={args.interrupt_delay}&trials={args.trials}"
        f"&video={int(args.video)}&watch={int(args.watch)}&mix={args.mix}"
    )
    url = f"http://{host}:{port}/index.html?{query}"
    print(f"recording to {path}, raw input {'on' if args.raw else 'off'}", flush=True)
    print(f"url: {url}", flush=True)

    profile = None if args.no_browser else tempfile.mkdtemp(prefix="libhuman-chrome-")
    try:
        browser = start_browser(args.browser, url, profile) if profile else None
        wait(session, browser)
        if browser:
            browser.terminate()
            browser.wait()
        finish(args, session, recorder, server, devices, (path, seed, number, chains, started))
    finally:
        if profile:
            remove_profile(profile)


def remove_profile(profile: str) -> None:
    """remove the browser's profile. its helpers can outlive it and keep writing there for a moment,
    and a profile left behind costs memory on a tmpfs, so this tries again for a while, but never
    fails a session over it.
    """
    for _ in range(PROFILE_TRIES):
        shutil.rmtree(profile, ignore_errors=True)
        if not Path(profile).exists():
            return
        time.sleep(PROFILE_RETRY_S)


def finish(args, session, recorder, server, devices, run) -> None:
    """stop recording and write the session's metadata, which training needs to use it."""
    path, seed, number, chains, started = run
    if recorder:
        recorder.stop()
    server.shutdown()
    session.close()
    meta = {
        "seed": seed,
        "session_number": number,
        "chains": chains.split(","),
        "mix": args.mix,
        "started": started,
        "ended": time.time(),
        "desktop": desktop_settings(),
        "raw": args.raw,
        "dpi": args.dpi,
        "video": args.video,
        "began": session.began,
    }
    if recorder:
        meta["devices"] = {str(i): name for i, name in enumerate(devices)}
        meta["events_kept"] = recorder.kept
        meta["clock"] = estimate_clock(path)
    (path / "session.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"session saved in {path}", flush=True)


if __name__ == "__main__":
    main()
