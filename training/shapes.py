"""measure the shape of strokes, in plain python so tests can run it without a training runtime."""

import math
import statistics
from itertools import pairwise

import human
from training.dataset import SCALE_PX, STEP_MS

SPEED_BINS = 10
MIN_LONG_PX = 150
TAIL = 99
MIDDLE = (1280.0, 720.0)
MIN_WAIT_MS = 1e-6


def shapes(strokes: list[list[list[float]]]) -> dict:
    """measure strokes given as rows of (dx, dy) per step, in pixels."""
    rows = []
    profile = [[] for _ in range(SPEED_BINS)]
    for stroke in strokes:
        x = sum(step[0] for step in stroke)
        y = sum(step[1] for step in stroke)
        net = math.hypot(x, y)
        speeds = [math.hypot(*step) for step in stroke]
        length = sum(speeds)
        if net < MIN_LONG_PX or length <= 0:
            continue
        window = max(len(speeds) // 8, 1)
        smooth = [sum(speeds[i : i + window]) / window for i in range(max(len(speeds) - window, 1))]
        rows.append(
            (
                net / length,
                (smooth.index(max(smooth)) + window / 2) / len(speeds),
                len(speeds) * STEP_MS,
                max(smooth) / (length / len(speeds)),
                *ending(stroke, (x, y)),
            )
        )
        for index, speed in enumerate(speeds):
            profile[min(index * SPEED_BINS // len(speeds), SPEED_BINS - 1)].append(speed / (length / len(speeds)))
    if not rows:
        return {}
    return {
        "strokes": len(rows),
        "straightness": statistics.median(row[0] for row in rows),
        "peak_position": statistics.median(row[1] for row in rows),
        "duration_ms": statistics.median(row[2] for row in rows),
        "peak_over_mean": statistics.median(row[3] for row in rows),
        "jitter": statistics.median(jitter(stroke) for stroke in strokes if len(stroke) > 3),
        "stray_p99": tail([row[4] for row in rows]),
        "last_step_p99": tail([row[5] for row in rows]),
        "profile": [round(statistics.median(values), 2) if values else 0.0 for values in profile],
    }


def ending(stroke: list[list[float]], end: tuple[float, float]) -> tuple[float, float]:
    """return how far a stroke strayed from its end, and its last step, as shares of how far it went.
    a network's rare bad draws show here and not in its likelihood.
    """
    net, at, farthest = math.hypot(*end), (0.0, 0.0), 0.0
    for step in stroke:
        farthest = max(farthest, math.hypot(end[0] - at[0], end[1] - at[1]))
        at = (at[0] + step[0], at[1] + step[1])
    return farthest / net, math.hypot(*stroke[-1]) / net


def tail(values: list[float]) -> float:
    return sorted(values)[min(len(values) * TAIL // 100, len(values) - 1)]


def jitter(stroke: list[list[float]]) -> float:
    """return how much speed changes from step to step, against the speed itself."""
    speeds = [math.hypot(*step) for step in stroke]
    mean = sum(speeds) / len(speeds)
    return statistics.mean(abs(b - a) for a, b in pairwise(speeds)) / mean if mean else 0.0


def hand_tuned(model: human.Model, real: list[list[float]]) -> list[list[float]]:
    """draw a core model's stroke to the same goal in the same time, resampled to the same steps. it
    starts mid screen, since the core keeps a pointer on the screen and a goal may lie either way.
    """
    goal_x, goal_y = real[0][2] * SCALE_PX, real[0][3] * SCALE_PX
    out, x, y, from_x, from_y, elapsed, following = [], 0.0, 0.0, 0.0, 0.0, 0.0, STEP_MS
    drawn = model.stroke(*MIDDLE, MIDDLE[0] + goal_x, MIDDLE[1] + goal_y, len(real) * STEP_MS)
    for wait, px, py in ((wait, px - MIDDLE[0], py - MIDDLE[1]) for wait, px, py in drawn):
        while following <= elapsed + wait:
            share = (following - elapsed) / max(wait, MIN_WAIT_MS)
            at_x, at_y = from_x + (px - from_x) * share, from_y + (py - from_y) * share
            out.append([at_x - x, at_y - y])
            x, y = at_x, at_y
            following += STEP_MS
        from_x, from_y, elapsed = px, py, elapsed + wait
    return out


def real_steps(stroke: list[list[float]]) -> list[list[float]]:
    return [[row[0] * SCALE_PX, row[1] * SCALE_PX] for row in stroke]
