"""turn recorded sessions into training examples, split by session so tests see unseen data.

pointer examples are strokes of mouse counts in fixed time steps, each aimed at the point the stroke
ended on.
key examples are typed runs: the gap and hold of every key, with the keys around it.
"""

import json
import math
from itertools import pairwise
from pathlib import Path

from training.counts import count_moves

STEP_MS = 10
STROKE_GAP_MS = 30
MIN_STROKE_COUNTS = 40
MAX_STEPS = 200
SCALE_PX = 1000.0
LOG_MS_SCALE = 8.0
MIN_RUN_KEYS = 8
MAX_KEY_GAP_MS = 2000
KEYS = " abcdefghijklmnopqrstuvwxyz0123456789.,;:'\"-_=+/\\()[]{}<>!?@#$%^&*~`|"
UNKNOWN_KEY = len(KEYS)
BACKSPACE_KEY = len(KEYS) + 1
ENTER_KEY = len(KEYS) + 2
TOKENS = len(KEYS) + 3
MODIFIER_FIELDS = {"Control": "ctrl", "Alt": "alt", "Meta": "meta", "Shift": "shift"}
MODIFIER_MAX_MS = 3000


def load(path: Path) -> list[dict]:
    with (path / "ui.jsonl").open(encoding="utf-8") as lines:
        events = sorted((json.loads(line) for line in lines), key=lambda event: event["t"])
    start = next((event["t"] for event in events if event["kind"] == "start"), None)
    return [] if start is None else [event for event in events if event["t"] >= start]


def split_strokes(moves: list[dict]) -> list[list[dict]]:
    strokes, current = [], []
    for move in moves:
        if current and move["t"] - current[-1]["t"] > STROKE_GAP_MS:
            strokes.append(current)
            current = []
        current.append(move)
    strokes.append(current)
    return [stroke for stroke in strokes if len(stroke) >= 3]


def resample(stroke: list[dict]) -> list[tuple[float, float]]:
    """return the position every step, so sequences do not depend on event timing."""
    samples, index = [], 0
    start, end = stroke[0]["t"], stroke[-1]["t"]
    steps = int((end - start) / STEP_MS) + 1
    for step in range(steps + 1):
        at = min(start + step * STEP_MS, end)
        while index < len(stroke) - 2 and stroke[index + 1]["t"] < at:
            index += 1
        a, b = stroke[index], stroke[index + 1]
        share = (at - a["t"]) / max(b["t"] - a["t"], 1e-6)
        samples.append((a["x"] + (b["x"] - a["x"]) * share, a["y"] + (b["y"] - a["y"]) * share))
    return samples


def stroke_example(stroke: list[dict]) -> list[list[float]] | None:
    """return rows of (dx, dy, remaining x, remaining y), in thousands of pixels.

    the model sees how far is left, not where it is, so a stroke means the same anywhere on screen.
    """
    points = resample(stroke)[: MAX_STEPS + 1]
    goal_x, goal_y = points[-1]
    if len(points) < 3 or math.hypot(goal_x - points[0][0], goal_y - points[0][1]) < MIN_STROKE_COUNTS:
        return None
    return [
        [(b[0] - a[0]) / SCALE_PX, (b[1] - a[1]) / SCALE_PX, (goal_x - a[0]) / SCALE_PX, (goal_y - a[1]) / SCALE_PX]
        for a, b in pairwise(points)
    ]


def key_token(key: str) -> int:
    if key == "Backspace":
        return BACKSPACE_KEY
    if key == "Enter":
        return ENTER_KEY
    index = KEYS.find(key.lower())
    return UNKNOWN_KEY if len(key) != 1 or index < 0 else index


class Modifiers:
    """track which modifiers are down. newer logs state them on every key. in older ones a release
    can go missing when focus moves, so a modifier is only believed for a moment after its press.
    """

    def __init__(self):
        self.down: dict[str, float] = {}

    def update(self, event: dict) -> set[str]:
        if "ctrl" in event:
            return {name for name, field in MODIFIER_FIELDS.items() if event[field]}
        self.down = {key: t for key, t in self.down.items() if event["t"] - t < MODIFIER_MAX_MS}
        if event["kind"] == "keydown" and event["key"] in MODIFIER_FIELDS:
            self.down[event["key"]] = event["t"]
        elif event["kind"] == "keyup":
            self.down.pop(event["key"], None)
        return set(self.down)


def key_runs(events: list[dict]) -> list[list[tuple[int, float, float]]]:
    """return runs of (token, log gap since the last key, log hold), split at long pauses."""
    runs, current, down, last, modifiers = [], [], {}, None, Modifiers()
    for event in events:
        held = modifiers.update(event) if event["kind"] in ("keydown", "keyup") else set()
        if event["kind"] == "keydown" and not event["repeat"]:
            if len(event["key"]) > 1 and event["key"] not in ("Backspace", "Enter") or held - {"Shift"}:
                continue
            if last is not None and event["t"] - last > MAX_KEY_GAP_MS and current:
                runs.append(current)
                current = []
            gap = event["t"] - last if last is not None else 0.0
            row = [key_token(event["key"]), math.log1p(gap) / LOG_MS_SCALE, None]
            current.append(row)
            down[event["code"]] = (row, event["t"])
            last = event["t"]
        elif event["kind"] == "keyup" and event["code"] in down:
            row, pressed = down.pop(event["code"])
            row[2] = math.log1p(event["t"] - pressed) / LOG_MS_SCALE
    runs.append(current)
    return [[tuple(row) for row in run if row[2] is not None] for run in runs if len(run) >= MIN_RUN_KEYS]


def examples(path: Path) -> dict:
    """return pointer strokes in mouse counts, which a session without raw input lacks, and typed runs."""
    events = load(path)
    moves = count_moves(path, events)
    strokes = [example for stroke in split_strokes(moves) if (example := stroke_example(stroke))] if moves else []
    return {"strokes": strokes, "runs": key_runs(events)}
