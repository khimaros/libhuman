"""put pointer motion in mouse counts, which is what a hand makes before any host turns it into
pixels. the browser only sees pixels after the desktop's pointer acceleration, so a model trained
on them carries that desktop along. raw sessions record each hardware report, and the session's
clock estimate puts those reports on the browser's clock.
"""

import bisect
import csv
import json
import math
import statistics
from itertools import pairwise
from pathlib import Path

EV_SYN, EV_REL = "0", "2"
REL_X, REL_Y = "0", "1"
# how much motion one estimate of pixels per count is taken over, and the speeds it is binned by
CURVE_WINDOW_MS = 20
CURVE_MIN_COUNTS = 2
CURVE_SPEEDS = (0.1, 0.2, 0.4, 0.8, 1.6, 3.2, 6.4, 12.8)
POSITIONED = ("press", "release", "wheel")


def raw_reports(path: Path) -> list[tuple[int, int, int]]:
    """return (microseconds, dx, dy) for each hardware report that moved the pointer."""
    source = path / "input.csv"
    if not source.exists():
        return []
    reports, x, y = [], 0, 0
    with source.open(encoding="utf-8") as lines:
        for row in csv.DictReader(lines):
            if row["type"] == EV_REL and row["code"] in (REL_X, REL_Y):
                value = int(row["value"])
                x, y = (x + value, y) if row["code"] == REL_X else (x, y + value)
            elif row["type"] == EV_SYN and (x or y):
                reports.append((int(row["us"]), x, y))
                x, y = 0, 0
    return reports


def clock_offset(path: Path) -> float | None:
    """return evdev time minus browser time in ms, or None for a session without raw input."""
    meta = path / "session.json"
    clock = json.loads(meta.read_text(encoding="utf-8")).get("clock") if meta.exists() else None
    return clock["evdev_minus_browser_ms"] if clock else None


def session_reports(path: Path, events: list[dict]) -> list[tuple[float, int, int]]:
    """return (browser ms, dx, dy) for each report once the session started. motion before that,
    such as clicking begin and allowing fullscreen, is not part of the work.
    """
    offset = clock_offset(path)
    if offset is None:
        return []
    started = next((event["t"] for event in events if event["kind"] == "start"), events[0]["t"] if events else 0.0)
    reports = ((us / 1000 - offset, dx, dy) for us, dx, dy in raw_reports(path))
    return [report for report in reports if report[0] >= started]


def count_moves(path: Path, events: list[dict]) -> list[dict]:
    """return the hand's position in counts after each report, on the browser's clock."""
    moves, x, y = [], 0, 0
    for t, dx, dy in session_reports(path, events):
        x, y = x + dx, y + dy
        moves.append({"kind": "move", "t": t, "x": float(x), "y": float(y)})
    return moves


def path_length(moves: list[dict]) -> float:
    return sum(math.hypot(b["x"] - a["x"], b["y"] - a["y"]) for a, b in pairwise(moves))


def moved(path: Path, events: list[dict]) -> tuple[float, float]:
    """return how far the pointer went in pixels and the hand in counts, over the whole session."""
    pixels = [event for event in events if event["kind"] == "move"]
    return path_length(pixels), path_length(count_moves(path, events))


def in_counts(path: Path, events: list[dict]) -> list[dict] | None:
    """return the events with pointer motion in counts: moves come from the reports, presses sit
    where the hand was, and target sizes are scaled by the session's pixels per count.
    """
    moves = count_moves(path, events)
    if not moves:
        return None
    pixels, counts = moved(path, events)
    gain = pixels / max(counts, 1.0)
    times = [move["t"] for move in moves]
    counted = list(moves)
    for event in events:
        if event["kind"] == "move":
            continue
        if event["kind"] in POSITIONED and "x" in event:
            index = bisect.bisect_right(times, event["t"]) - 1
            at = moves[index] if index >= 0 else {"x": 0.0, "y": 0.0}
            event = {**event, "x": at["x"], "y": at["y"]}
            if event.get("rect"):
                rect = event["rect"]
                event["rect"] = {**rect, "w": rect["w"] / gain, "h": rect["h"] / gain}
        counted.append(event)
    return sorted(counted, key=lambda event: event["t"])


def curve_samples(path: Path, events: list[dict]) -> list[tuple[float, float]]:
    """return (counts per ms, pixels per count) over short windows of one session."""
    moves, pixels = count_moves(path, events), [event for event in events if event["kind"] == "move"]
    if not moves or len(pixels) < 2:
        return []
    times, pixel_times = [move["t"] for move in moves], [move["t"] for move in pixels]
    samples, start = [], pixels[0]["t"]
    while start < pixels[-1]["t"]:
        end = start + CURVE_WINDOW_MS
        p0, p1 = bisect.bisect_left(pixel_times, start), bisect.bisect_left(pixel_times, end) - 1
        c0, c1 = bisect.bisect_left(times, start), bisect.bisect_left(times, end) - 1
        if p1 > p0 and c1 > c0:
            counts = math.hypot(moves[c1]["x"] - moves[c0]["x"], moves[c1]["y"] - moves[c0]["y"])
            moved = math.hypot(pixels[p1]["x"] - pixels[p0]["x"], pixels[p1]["y"] - pixels[p0]["y"])
            if counts >= CURVE_MIN_COUNTS:
                samples.append((counts / CURVE_WINDOW_MS, moved / counts))
        start = end
    return samples


def gain_curve(samples: list[tuple[float, float]]) -> list[list[float]]:
    """return [counts per ms, pixels per count] at each speed with data: the desktop's pointer
    acceleration as the recordings saw it.
    """
    curve, low = [], 0.0
    for high in CURVE_SPEEDS:
        ratios = [ratio for speed, ratio in samples if low < speed <= high]
        if ratios:
            curve.append([math.sqrt(max(low, high / 2) * high), statistics.median(ratios)])
        low = high
    return curve
