"""a read-only view of a headless session. the page is only an image, so it cannot take input."""

import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BROWSER = "google-chrome"
BROWSER_FLAGS = ["--no-first-run", "--no-default-browser-check", "--start-maximized"]
BOUNDARY = "frame"
PAGE = b"""<!doctype html><title>libhuman</title>
<style>html,body{margin:0;height:100%;background:#000}img{width:100%;height:100%;object-fit:contain}</style>
<img src="stream" alt="">
"""
FRAME_WAIT_S = 1.0


class Frames:
    """the latest frame, handed to every viewer as it arrives."""

    def __init__(self):
        self.changed = threading.Condition()
        self.frame = b""
        self.number = 0
        self.closed = False

    def publish(self, frame: bytes) -> None:
        with self.changed:
            self.frame, self.number = frame, self.number + 1
            self.changed.notify_all()

    def close(self) -> None:
        with self.changed:
            self.closed = True
            self.changed.notify_all()

    def after(self, number: int) -> tuple[int, bytes] | None:
        with self.changed:
            self.changed.wait_for(lambda: self.number > number or self.closed, FRAME_WAIT_S)
            return None if self.closed else (self.number, self.frame)


def make_handler(frames: Frames) -> type:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            if self.path == "/stream":
                return self.stream()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)

        def stream(self):
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.end_headers()
            number = 0
            try:
                while latest := frames.after(number):
                    number, frame = latest
                    if not frame:
                        continue
                    head = f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n"
                    self.wfile.write(head.encode() + frame + b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


class Viewer:
    """serve frames on loopback, and open a plain window on them unless asked not to."""

    def __init__(self, window: bool):
        self.frames = Frames()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.frames))
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address[:2]
        self.url = f"http://{host}:{port}/"
        self.window = None
        self.profile = None
        if window:
            self.profile = tempfile.mkdtemp(prefix="libhuman-view-")
            command = [BROWSER, f"--user-data-dir={self.profile}", *BROWSER_FLAGS, f"--app={self.url}"]
            self.window = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def closed_by_user(self) -> bool:
        return self.window is not None and self.window.poll() is not None

    def close(self) -> None:
        self.frames.close()
        self.server.shutdown()
        if self.window:
            self.window.terminate()
            self.window.wait()
            shutil.rmtree(self.profile, ignore_errors=True)
