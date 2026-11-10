"""record raw evdev input, keeping events only while the capture app says it has focus.

devices are never grabbed, so the desktop keeps working normally.
"""

import fcntl
import os
import re
import select
import struct
import threading
import time
from pathlib import Path

DEVICES_PATH = Path("/proc/bus/input/devices")
EVENT_FORMAT = "qqHHi"
EVENT_SIZE = struct.calcsize(EVENT_FORMAT)
READ_EVENTS = 256
POLL_SECONDS = 0.1
HEADER = "us,device,type,code,value\n"
GATE_ROW = "gate"

EVIOCSCLOCKID = 0x400445A0
KEY_A_BIT = 1 << 30


def _is_pointer_or_keyboard(block: str, handlers: str) -> bool:
    """match mice and typing keyboards, skipping power buttons and audio jacks."""
    if re.search(r"\bmouse\d+\b", handlers):
        return True
    if not re.search(r"\bkbd\b", handlers):
        return False
    keys = re.search(r"B: KEY=(.*)", block)
    return bool(keys and int(keys.group(1).split()[-1], 16) & KEY_A_BIT)


def find_devices(pattern: str = "", devices_path: Path = DEVICES_PATH) -> dict[str, Path]:
    """return event nodes of matching input devices, or all mice and keyboards when pattern is empty."""
    devices = {}
    for block in devices_path.read_text(encoding="utf-8").split("\n\n"):
        name = re.search(r'N: Name="(.*)"', block)
        handlers = re.search(r"H: Handlers=(.*)", block)
        event = re.search(r"\b(event\d+)\b", handlers.group(1)) if handlers else None
        if not (name and handlers and event):
            continue
        matched = (
            bool(re.search(pattern, name.group(1))) if pattern else _is_pointer_or_keyboard(block, handlers.group(1))
        )
        if matched:
            devices[f"{name.group(1)} ({event.group(1)})"] = Path("/dev/input") / event.group(1)
    return devices


def open_device(path: Path) -> int:
    """open a device on the monotonic clock, the one browser timestamps come from.

    read-write keeps a test fifo open between its writers. a fifo has no clock to set.
    """
    fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack("i", time.CLOCK_MONOTONIC))
    except OSError:
        pass
    return fd


class Gate:
    """closed unless the app reported focus recently, so a crashed app stops the recording."""

    def __init__(self, timeout: float):
        self.timeout = timeout
        self.lock = threading.Lock()
        self.focused = False
        self.seen = 0.0

    def report(self, focused: bool) -> None:
        with self.lock:
            self.focused, self.seen = focused, time.monotonic()

    def is_open(self) -> bool:
        with self.lock:
            return self.focused and time.monotonic() - self.seen < self.timeout


class Recorder(threading.Thread):
    """write one row per evdev event, including the SYN_REPORT that ends each hardware report."""

    def __init__(self, devices: dict[str, Path], output: Path, gate: Gate):
        super().__init__(daemon=True)
        self.devices, self.output, self.gate = devices, output, gate
        self.halt = threading.Event()
        self.kept = 0

    def run(self) -> None:
        sources = {open_device(path): index for index, path in enumerate(self.devices.values())}
        was_open = False
        with self.output.open("w", encoding="ascii") as sink:
            sink.write(HEADER)
            while not self.halt.is_set():
                is_open = self.gate.is_open()
                if is_open != was_open:
                    now = time.clock_gettime_ns(time.CLOCK_MONOTONIC) // 1000
                    sink.write(f"{now},{GATE_ROW},0,0,{int(is_open)}\n")
                    was_open = is_open
                for fd in select.select(list(sources), [], [], POLL_SECONDS)[0]:
                    self._drain(fd, sources[fd], sink, is_open)
        for fd in sources:
            os.close(fd)

    def _drain(self, fd: int, device: int, sink, keep: bool) -> None:
        """read everything waiting, because a slow reader loses events to the kernel buffer."""
        data = os.read(fd, EVENT_SIZE * READ_EVENTS)
        # the gate is checked again, as it can close while this read was waiting
        if not keep or not self.gate.is_open():
            return
        for sec, usec, event_type, code, value in struct.iter_unpack(EVENT_FORMAT, data):
            sink.write(f"{sec * 1_000_000 + usec},{device},{event_type},{code},{value}\n")
            self.kept += 1

    def stop(self) -> None:
        self.halt.set()
        self.join()
