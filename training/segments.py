"""cut a recorded session into the behaviors a model has to reproduce, linking each path to its goal.

the log holds pointer samples and actions on one clock, with nothing saying which path led to which
click. this pairs them, and every behavior becomes rows of (inputs, targets), so each model trains
the same way. times are scaled logs of milliseconds, the same as the key model's.
"""

import bisect
import math
from collections import Counter
from itertools import pairwise
from pathlib import Path

from training.counts import in_counts, session_reports
from training.dataset import LOG_MS_SCALE, MODIFIER_FIELDS, Modifiers, load, split_strokes

LOG_PX_SCALE = 8.0
LOG_SIZE_SCALE = 6.0
LOG_COUNT_SCALE = 3.0
LOG_SPEED_SCALE = 4.0
MIN_MOVE_PX = 3
# a slow hand moves about 3 counts per pixel, so this is the same smallest stroke in counts
MIN_MOVE_COUNTS = 10
PLAN_PAUSE_MS = 800
SHARE_LIMIT = 3.0
CLICK_MOVE_PX = 5
DRAG_MIN_PX = 12
DOUBLE_MS = 500
MAX_LEAVE_MS = 5000
# a press on the hold drill lasts as long as its cue asks, so it trains holds and never clicks
HOLD_TARGET = "drill:hold"
MAX_PAUSE_MS = 60000
BURST_GAP_MS = 700
NOTCH = 120
NOTCH_SCALE = 4.0
MAX_BURST_INDEX = 20
REPORT_GAP_US = 30000
REPORT_CHUNK = 256
REPORT_WINDOW_US = 10000
KIND_KEYS = ("mouse", "key", "wheel")
STEP_KINDS = ("step_start", "trial")
CARET_KEYS = {"ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"}
SPATIAL = ("move", "click")
EDITS = ("back", "delete", "char", "word")
MAX_SPATIAL_EDIT = 8
TERMINAL_LINE = "terminal:line"
ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
# a resting hand: motion this close together is one nudge, a nudge this close to an action belongs
# to it, and anything farther than this has a purpose, such as underlining words while reading.
# after typing the hand is on the keys, so only a mouse action starts a rest
FIDGET_GAP_MS = 150
FIDGET_QUIET_MS = 1000
MAX_FIDGET_COUNTS = 60
ACTION_KINDS = ("press", "release", "keydown", "wheel")
RESTING_AFTER = ("release", "wheel")
READING = "drill-read"
# the pointer while reading is sampled this often, and its steps, a small share of the passage,
# are scaled up to the size the networks train well on
READ_STEP_MS = 50
READ_SCALE = 10.0
# a shortcut's key is a character, a key that moves the caret, or another key such as backspace, and
# no recorded wait in one ran past this
NAVIGATION = {"ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"}
MAX_CHORD_MS = 3000


def log_ms(value: float) -> float:
    return math.log1p(max(value, 0.0)) / LOG_MS_SCALE


def log_size(value: float) -> float:
    return math.log1p(max(value, 0.0)) / LOG_SIZE_SCALE


def clamp(value: float, limit: float = SHARE_LIMIT) -> float:
    return max(-limit, min(limit, value))


def mouse_presses(events: list[dict]) -> list[dict]:
    return [event for event in events if event["kind"] == "press" and "button" in event]


def path_px(stroke: list[dict]) -> float:
    return sum(math.hypot(b["x"] - a["x"], b["y"] - a["y"]) for a, b in pairwise(stroke))


def pair_releases(events: list[dict]) -> list[tuple[dict, dict]]:
    """match each press with the release of the same button."""
    pairs, held = [], {}
    for event in events:
        if event["kind"] == "press" and "button" in event:
            held[event["button"]] = event
        elif event["kind"] == "release" and event.get("button") in held:
            pairs.append((held.pop(event["button"]), event))
    return pairs


class Timeline:
    """pointer samples and actions in time order, so spans can be looked up by time."""

    def __init__(self, events: list[dict]):
        self.moves = [event for event in events if event["kind"] == "move"]
        self.times = [move["t"] for move in self.moves]
        kinds = ("press", "release", "keydown", "wheel")
        # keys are logged as a press as well as a keydown, and only one of them is the action
        self.actions = [
            e for e in events if e["kind"] in kinds and not e.get("repeat") and (e["kind"] != "press" or "button" in e)
        ]
        self.action_times = [event["t"] for event in self.actions]

    def between(self, start: float, end: float) -> list[dict]:
        return self.moves[bisect.bisect_right(self.times, start) : bisect.bisect_left(self.times, end)]

    def anchor(self, moment: float) -> float:
        """return when the last action before this moment happened."""
        index = bisect.bisect_left(self.action_times, moment) - 1
        return self.action_times[index] if index >= 0 else 0.0

    def next_move(self, moment: float) -> float | None:
        index = bisect.bisect_right(self.times, moment)
        return self.times[index] if index < len(self.times) else None


def planned_strokes(moves: list[dict], least: float = MIN_MOVE_PX) -> list[list[dict]]:
    """return the strokes of one reach, dropping wandering before the last long pause."""
    strokes = [stroke for stroke in split_strokes(moves) if path_px(stroke) >= least] if moves else []
    start = 0
    for index, (a, b) in enumerate(pairwise(strokes), 1):
        if b[0]["t"] - a[-1]["t"] > PLAN_PAUSE_MS:
            start = index
    return strokes[start:]


def stroke_row(
    stroke: list[dict], press: dict, size: list[float], previous: list[float], gap: float, last: bool
) -> tuple:
    """describe a stroke against what was left to cover, so aim error and overshoot are explicit."""
    left_x, left_y = press["x"] - stroke[0]["x"], press["y"] - stroke[0]["y"]
    move_x, move_y = stroke[-1]["x"] - stroke[0]["x"], stroke[-1]["y"] - stroke[0]["y"]
    left = max(math.hypot(left_x, left_y), 1.0)
    along = clamp((move_x * left_x + move_y * left_y) / left**2)
    across = clamp((move_y * left_x - move_x * left_y) / left**2)
    outputs = [log_ms(stroke[-1]["t"] - stroke[0]["t"]), along, across, log_ms(gap)]
    return [math.log1p(left) / LOG_PX_SCALE, *size, *previous], [*outputs, float(last)]


def reach_rows(timeline: Timeline, press: dict) -> list[tuple]:
    """return one row per stroke of the reach that ended in this press, in counts."""
    strokes = planned_strokes(timeline.between(timeline.anchor(press["t"]), press["t"]), MIN_MOVE_COUNTS)
    rect = press.get("rect") or {}
    size = [log_size(rect.get("w", 0)), log_size(rect.get("h", 0))]
    rows, previous = [], [0.0, 0.0, 0.0, 0.0]
    for index, stroke in enumerate(strokes):
        last = index == len(strokes) - 1
        following = press["t"] if last else strokes[index + 1][0]["t"]
        row = stroke_row(stroke, press, size, previous, following - stroke[-1]["t"], last)
        rows.append(row)
        previous = row[1][:4]
    return rows


def click_row(timeline: Timeline, press: dict, release: dict) -> tuple:
    rect = press.get("rect") or {}
    width, height = rect.get("w", 0), rect.get("h", 0)
    off_x = (press["x"] - rect.get("x", 0) - width / 2) / width if width else 0.0
    off_y = (press["y"] - rect.get("y", 0) - height / 2) / height if height else 0.0
    moved = timeline.next_move(release["t"])
    leave = min(moved - release["t"], MAX_LEAVE_MS) if moved is not None else MAX_LEAVE_MS
    buttons = [float(press["button"] == number) for number in range(3)]
    return [log_size(width), log_size(height), *buttons], [
        clamp(off_x, 1.0),
        clamp(off_y, 1.0),
        log_ms(release["t"] - press["t"]),
        log_ms(leave),
    ]


def drag_row(timeline: Timeline, press: dict, release: dict, path: list[dict]) -> tuple:
    distance = math.hypot(release["x"] - press["x"], release["y"] - press["y"])
    rect = release.get("rect") or {}
    moved = [
        move
        for move, step in zip(path[1:], pairwise(path), strict=True)
        if step[0]["x"] != step[1]["x"] or step[0]["y"] != step[1]["y"]
    ]
    first, final = moved[0]["t"], moved[-1]["t"]
    reached = max(
        ((m["x"] - press["x"]) * (release["x"] - press["x"]) + (m["y"] - press["y"]) * (release["y"] - press["y"]))
        for m in path
    )
    over = clamp(reached / max(distance, 1.0) ** 2 - 1, 1.0)
    inputs = [math.log1p(distance) / LOG_PX_SCALE, log_size(rect.get("w", 0)), log_size(rect.get("h", 0))]
    return inputs, [log_ms(first - press["t"]), log_ms(final - first), log_ms(release["t"] - final), over]


def pointer_actions(timeline: Timeline, events: list[dict], counted: list[dict] | None) -> dict:
    """split presses into reaches, clicks, double clicks, and drags. whether a press dragged is read
    on screen, and the motion of reaches and drags in counts, which a session without raw input lacks.
    """
    found = {"reaches": [], "clicks": [], "doubles": [], "drags": []}
    hand = Timeline(counted) if counted else None
    held = pair_releases(counted) if counted else [None] * len(pair_releases(events))
    last = None
    for (press, release), moved in zip(pair_releases(events), held, strict=True):
        if hand and moved and (rows := reach_rows(hand, moved[0])):
            found["reaches"].append(rows)
        path = timeline.between(press["t"], release["t"] + 1)
        clicked = False
        if len(path) >= 3 and max(math.hypot(m["x"] - press["x"], m["y"] - press["y"]) for m in path) >= DRAG_MIN_PX:
            carried = hand.between(moved[0]["t"], moved[1]["t"] + 1) if hand and moved else []
            if math.hypot(release["x"] - press["x"], release["y"] - press["y"]) >= DRAG_MIN_PX and len(carried) >= 3:
                found["drags"].append(drag_row(hand, *moved, carried))
        elif press.get("target") != HOLD_TARGET:
            clicked = True
            if last and press["t"] - last[0]["t"] < DOUBLE_MS and press.get("id") == last[0].get("id"):
                # both presses of a double click differ from a single one, so neither trains clicks
                found["clicks"].pop()
                found["doubles"].append(double_row(*last, press, release))
                clicked = False
            else:
                found["clicks"].append(click_row(timeline, press, release))
        last = (press, release) if clicked else None
    return found


def double_row(first: dict, lifted: dict, second: dict, released: dict) -> tuple:
    """return a double click's first hold, the time the button was up, and its second hold."""
    width = log_size((second.get("rect") or {}).get("w", 0))
    times = [lifted["t"] - first["t"], second["t"] - lifted["t"], released["t"] - second["t"]]
    return [width], [log_ms(time) for time in times]


def scroll_rows(events: list[dict]) -> list[list[tuple]]:
    """return bursts of wheel events. signs are against the burst's first direction, so reversals show."""
    wheels = [event for event in events if event["kind"] == "wheel" and event.get("dy")]
    bursts, current = [], []
    for event in wheels:
        if current and event["t"] - current[-1]["t"] > BURST_GAP_MS:
            bursts.append(current)
            current = []
        current.append(event)
    bursts.append(current)
    return [burst_rows(burst) for burst in bursts if burst]


def burst_rows(burst: list[dict]) -> list[tuple]:
    direction = math.copysign(1, burst[0]["dy"])
    rows, gap, notches, previous = [], 0.0, 0.0, burst[0]["t"]
    for index, event in enumerate(burst):
        made = event["dy"] * direction / NOTCH / NOTCH_SCALE
        waited = log_ms(event["t"] - previous)
        rows.append(([gap, notches, min(index, MAX_BURST_INDEX) / MAX_BURST_INDEX], [waited, made]))
        gap, notches, previous = waited, made, event["t"]
    return rows


def draws_between(events: list[dict]) -> tuple[list[float], list[int]]:
    draws = [event for event in events if event["kind"] == "draw"]
    return [event["t"] for event in draws], [len(event.get("shown", event.get("targets", []))) for event in draws]


def kind_of(event: dict) -> str:
    if event["kind"] == "keydown":
        return "key"
    return "wheel" if event["kind"] == "wheel" else "mouse"


def set_off(timeline: Timeline, start: float, end: float) -> float:
    """return when the hand left for the next target. it often twitches while a person is still
    reading, so the first motion would understate how long they took.
    """
    strokes = planned_strokes(timeline.between(start, end))
    return strokes[0][0]["t"] if strokes else end


def pause_rows(timeline: Timeline, events: list[dict]) -> list[tuple]:
    """return how long passed between kinds of action, and how much the screen changed meanwhile.

    runs of keys and wheel notches have their own models, so they are left out unless a new step or
    drill trial came between, which makes a person stop and read.
    """
    times, sizes = draws_between(events)
    steps = [event["t"] for event in events if event["kind"] in STEP_KINDS]
    started = [event for event in timeline.actions if event["kind"] != "release"]
    releases = [event["t"] for event in timeline.actions if event["kind"] == "release"]
    rows = []
    for a, b in pairwise(started):
        before, after = kind_of(a), kind_of(b)
        # a click's own hold is planned separately, so the pause starts once the button is up
        index = bisect.bisect_right(releases, a["t"])
        free = releases[index] if index < len(releases) and releases[index] < b["t"] else a["t"]
        end = set_off(timeline, free, b["t"]) if after == "mouse" else b["t"]
        pause = end - free
        new_step = bisect.bisect_left(steps, end) > bisect.bisect_left(steps, free)
        if not 0 < pause <= MAX_PAUSE_MS or (before == after and before != "mouse" and not new_step):
            continue
        shown = sum(sizes[bisect.bisect_left(times, free) : bisect.bisect_left(times, end)])
        kinds = [float(before == key) for key in KIND_KEYS] + [float(after == key) for key in KIND_KEYS]
        rows.append(([*kinds, log_size(shown), float(new_step)], [log_ms(pause)]))
    return rows


def adjacent(a: str, b: str) -> bool:
    """return whether two keys touch, on one row or between rows, which sit about half a key apart."""
    places = {key: (row, column) for row, keys in enumerate(ROWS) for column, key in enumerate(keys)}
    if a not in places or b not in places:
        return False
    (row_a, column_a), (row_b, column_b) = places[a], places[b]
    return (row_a == row_b and abs(column_a - column_b) == 1) or (
        abs(row_a - row_b) == 1 and -1 <= column_a - column_b <= 1
    )


def mistake_kind(deleted: str, retyped: str, before: str) -> str:
    """name what went wrong from what was erased and what replaced it."""
    deleted, retyped = deleted.lower(), retyped.lower()
    if not deleted or not retyped:
        return "unknown"
    if deleted == retyped:
        return "second_thought"
    if sorted(deleted[:2]) == sorted(retyped[:2]) and len(deleted) > 1:
        return "swapped"
    at = next((i for i, (a, b) in enumerate(zip(deleted, retyped, strict=False)) if a != b), 0)
    wrong, right = deleted[at], retyped[at]
    if wrong == (deleted[at - 1] if at else before.lower()):
        return "doubled"
    return "neighbor" if adjacent(wrong, right) else "other"


def word_erase(key: str, held: set, target: str | None) -> bool:
    """return whether a key erases a word. ctrl+w closes things outside the terminal, where it is
    no repair, and alt+backspace is the terminal's own form of it.
    """
    terminal = target == TERMINAL_LINE
    if key == "Backspace":
        return "Control" in held or (terminal and "Alt" in held)
    return key.lower() == "w" and "Control" in held and terminal


def edit_token(event: dict, held: set) -> tuple[str, str] | None:
    """name what a key does to text. shortcuts do nothing to it, even though they press a letter."""
    key = event["key"]
    if word_erase(key, held, event.get("target")):
        return "word", key
    if held - {"Shift"}:
        return ("move", key) if key in CARET_KEYS else None
    if key == "Backspace":
        return "back", key
    if key == "Delete":
        return "delete", key
    if key in CARET_KEYS:
        return "move", key
    return ("char", key) if len(key) == 1 else None


def edit_tokens(events: list[dict]) -> list[tuple]:
    """return (kind, value, time) for everything that edits text or moves within it."""
    tokens, modifiers, field = [], Modifiers(), None
    for event in events:
        if event["kind"] in ("keydown", "keyup"):
            held = modifiers.update(event)
            pressed = event["kind"] == "keydown" and not event["repeat"] and event["key"] not in MODIFIER_FIELDS
            if pressed and (token := edit_token(event, held)):
                field = event.get("target") if token[0] in ("char", "back", "word") else field
                tokens.append((*token, event["t"]))
        elif event["kind"] == "press" and "button" in event and field and event.get("target") == field:
            tokens.append(("click", "", event["t"]))
    return tokens


def spatial_repair(tokens: list[tuple], index: int) -> tuple[tuple | None, str, int]:
    """read caret moves and the short edit after them. it is a repair if it erases something or the
    caret goes back afterwards. moving and then just typing on is only typing somewhere else.
    """
    stop = index
    while stop < len(tokens) and tokens[stop][0] in SPATIAL:
        stop += 1
    end = stop
    while end < len(tokens) and end - stop < MAX_SPATIAL_EDIT and tokens[end][0] in EDITS:
        end += 1
    erased = any(token[0] != "char" for token in tokens[stop:end])
    returned = end < len(tokens) and tokens[end][0] in SPATIAL
    if end == stop or not (erased or returned):
        return None, "", stop
    end = end if returned else end - 1
    moves = sum(token[0] == "move" for token in tokens[index:stop])
    notice = tokens[index][2] - tokens[index - 1][2] if index else 0.0
    after = tokens[end][2] - tokens[stop][2]
    row = ([1.0], [log_ms(notice), math.log1p(moves) / LOG_COUNT_SCALE, log_ms(after)])
    method = "by_click" if any(token[0] == "click" for token in tokens[index:stop]) else "by_arrows"
    return row, method, end + 1


def erased_word(buffer: str) -> str:
    return buffer[len(buffer.rstrip().rpartition(" ")[0]) + (" " in buffer.rstrip()) :]


def mistake_rows(events: list[dict]) -> tuple[list[tuple], Counter, list[tuple]]:
    """return a row for each backward repair, counts of how repairs were made, and spatial repairs.

    the typed text shows what was erased and what replaced it, so this works in free typing as well
    as in passages. a repair in the middle of the text leaves the tracked text unknown, so it restarts.
    """
    tokens = edit_tokens(events)
    rows, kinds, spatial, buffer, index = [], Counter({"printed": 0}), [], "", 0
    while index < len(tokens):
        kind, value, moment = tokens[index]
        if kind == "char":
            buffer += value
            kinds["printed"] += 1
            index += 1
        elif kind in SPATIAL:
            start, (row, method, index) = index, spatial_repair(tokens, index)
            if row:
                spatial.append(row)
                kinds[method] += 1
                kinds["printed"] += sum(token[0] == "char" for token in tokens[start:index])
                buffer = ""
        elif kind == "delete":
            index += 1
        else:
            stop = index
            while stop + 1 < len(tokens) and tokens[stop + 1][0] == kind == "back":
                stop += 1
            deleted = erased_word(buffer) if kind == "word" else buffer[-(stop - index + 1) :]
            buffer = buffer[: len(buffer) - len(deleted)]
            following = tokens[stop + 1 : stop + 1 + len(deleted)]
            retyped = "".join(token[1] for token in following if token[0] == "char")
            kinds[mistake_kind(deleted, retyped, buffer[-1:])] += 1
            kinds["by_word" if kind == "word" else "by_backspace"] += 1
            notice = moment - tokens[index - 1][2] if index else 0.0
            after = tokens[stop + 1][2] - tokens[stop][2] if stop + 1 < len(tokens) else 0.0
            count = max(len(deleted), stop - index + 1)
            rows.append(([1.0], [log_ms(notice), math.log1p(count) / LOG_COUNT_SCALE, log_ms(after)]))
            index = stop + 1
    return rows, kinds, spatial


def hold_rows(events: list[dict]) -> list[tuple]:
    """return how long each hold really lasted, given how long its cue asked for."""
    return [
        ([log_ms(event["wanted"]), float(event["how"] == "key")], [log_ms(event["held"])])
        for event in events
        if event["kind"] == "trial_hold"
    ]


def chord_inputs(modifiers: int, key: str) -> list[float]:
    """describe a shortcut by how many modifiers it holds beyond one, and the kind of key it taps."""
    single = len(key) == 1
    moves = key in NAVIGATION
    return [float(modifiers - 1), float(single), float(moves), float(not single and not moves)]


def chord_row(chord: dict, released: float) -> tuple | None:
    lead = chord["down"] - max(chord["held"].values())
    hold, lag = chord["up"] - chord["down"], released - chord["up"]
    if max(lead, hold, lag) > MAX_CHORD_MS:
        return None
    return chord_inputs(len(chord["held"]), chord["key"]), [log_ms(lead), log_ms(hold), log_ms(lag)]


def chord_rows(events: list[dict]) -> list[tuple]:
    """return each shortcut's timing: from its last modifier going down to its key, how long the key
    was held, and from the key's release to the first modifier's. shift with a character is a
    capital, which typing times.
    """
    held, pressed, rows = {}, {}, []
    for event in events:
        if event["kind"] not in ("keydown", "keyup") or event.get("repeat"):
            continue
        key, moment = event["key"], event["t"]
        if event["kind"] == "keydown" and key in MODIFIER_FIELDS:
            held[key] = moment
        elif event["kind"] == "keydown" and held and not (set(held) == {"Shift"} and len(key) == 1):
            pressed[key] = {"key": key, "held": dict(held), "down": moment}
        elif event["kind"] == "keyup" and key in MODIFIER_FIELDS:
            rows += [chord_row(chord, moment) for chord in pressed.values() if key in chord["held"] and "up" in chord]
            pressed = {name: chord for name, chord in pressed.items() if key not in chord["held"]}
            held.pop(key, None)
        elif event["kind"] == "keyup" and key in pressed:
            pressed[key]["up"] = moment
    return [row for row in rows if row]


def modifier_click_row(timeline: Timeline, held: dict, press: dict, release: dict, up: float) -> tuple | None:
    lead, lag = press["t"] - max(held.values()), up - release["t"]
    if max(lead, lag) > MAX_CHORD_MS:
        return None
    path = timeline.between(press["t"], release["t"] + 1)
    dragged = any(math.hypot(m["x"] - press["x"], m["y"] - press["y"]) >= DRAG_MIN_PX for m in path)
    return [float(dragged), float(len(held) - 1)], [log_ms(lead), log_ms(lag)]


def modifier_click_rows(timeline: Timeline, events: list[dict]) -> list[tuple]:
    """return the timing of modifiers held through a press, as for a ctrl+click or a super+drag: from
    the last going down to the press, and from the release to the first coming up.
    """
    held, current, rows = {}, None, []
    for event in events:
        kind, key = event["kind"], event.get("key")
        if kind == "keydown" and key in MODIFIER_FIELDS and not event.get("repeat"):
            held[key] = event["t"]
        elif kind == "keyup" and key in MODIFIER_FIELDS:
            if current and "release" in current and key in current["held"]:
                rows.append(modifier_click_row(timeline, **current, up=event["t"]))
                current = None
            held.pop(key, None)
        elif kind == "press" and "button" in event:
            current = {"press": event, "held": dict(held)} if held else None
        elif kind == "release" and current and event.get("button") == current["press"]["button"]:
            current["release"] = event
    return [row for row in rows if row]


def entry_rows(events: list[dict]) -> list[list[float]]:
    """return where the pointer was, as shares of the screen, whenever a step or drill trial began:
    where the hand is when someone takes up a task. the start event logs the window before it goes
    fullscreen, so the screen is the desktop's box as last drawn, the first box drawn at the corner.
    """
    start = next((event for event in events if event["kind"] == "start" and event.get("width")), None)
    if start is None:
        return []
    rows, at, root, size = [], None, None, (start["width"], start["height"])
    for event in events:
        if event["kind"] == "draw":
            for box in event.get("shown", []):
                if root is None and box.get("x") == 0 and box.get("y") == 0:
                    root = box["id"]
                if box["id"] == root and box["w"] and box["h"]:
                    size = (box["w"], box["h"])
        elif event["kind"] == "move":
            at = (event["x"], event["y"])
        elif event["kind"] in STEP_KINDS and at is not None:
            rows.append([round(at[0] / size[0], 4), round(at[1] / size[1], 4)])
    return rows


def signed_log(value: float) -> float:
    return math.copysign(math.log1p(abs(value)), value) / LOG_COUNT_SCALE


def motion_bursts(moves: list[dict]) -> list[list[dict]]:
    """split hand positions into bursts of motion with stills between them."""
    bursts: list[list[dict]] = []
    for move in moves:
        if bursts and move["t"] - bursts[-1][-1]["t"] <= FIDGET_GAP_MS:
            bursts[-1].append(move)
        else:
            bursts.append([move])
    return bursts


def nudge_row(origin: tuple, burst: list[dict], rest: tuple, waited: float, first: bool) -> tuple[float, tuple]:
    """return how far one nudge reached, and its row: where the hand was against its rest, then the
    wait, the reach, the direction to its farthest point, and how long it took. a nudge often goes
    out and comes back, so its reach is the farthest it got, not where it ended.
    """
    far = max(burst, key=lambda move: math.hypot(move["x"] - origin[0], move["y"] - origin[1]))
    reach = math.hypot(far["x"] - origin[0], far["y"] - origin[1])
    unit = ((far["x"] - origin[0]) / reach, (far["y"] - origin[1]) / reach) if reach else (1.0, 0.0)
    took = burst[-1]["t"] - burst[0]["t"]
    targets = [log_ms(waited), math.log1p(reach) / LOG_COUNT_SCALE, *unit, log_ms(took), 0.0]
    return reach, (offset_inputs(origin, rest, first), targets)


def offset_inputs(origin: tuple, rest: tuple, first: bool) -> list[float]:
    return [float(first), signed_log(origin[0] - rest[0]), signed_log(origin[1] - rest[1])]


def resting_stretch(moves: list[dict], times: list[float], start: float, end: float) -> list[tuple]:
    """return the nudges between an action at `start` and the next at `end`, then how long the hand
    had kept still when the rest ended, which says the next wait was at least that long. a move too
    big to be a nudge ends the rest, because the hand is no longer where it rested.
    """
    until = end - FIDGET_QUIET_MS
    begin = bisect.bisect_right(times, start + FIDGET_QUIET_MS)
    if begin == 0 or start + FIDGET_QUIET_MS >= until:
        return []
    rest = (moves[begin - 1]["x"], moves[begin - 1]["y"])
    rows, origin, last = [], rest, start
    for burst in motion_bursts(moves[begin : bisect.bisect_left(times, until)]):
        reach, row = nudge_row(origin, burst, rest, burst[0]["t"] - last, not rows)
        if reach > MAX_FIDGET_COUNTS:
            until = burst[0]["t"]
            break
        rows.append(row)
        origin, last = (burst[-1]["x"], burst[-1]["y"]), burst[-1]["t"]
    still = [log_ms(until - last), 0.0, 0.0, 0.0, 0.0, 1.0]
    return [*rows, (offset_inputs(origin, rest, not rows), still)]


def reading_spans(events: list[dict]) -> list[tuple[float, float]]:
    """return when each reading trial began and ended."""
    starts = [event["t"] for event in events if event["kind"] == "trial" and event.get("drill") == READING]
    ends = [event["t"] for event in events if event["kind"] == "trial_read"]
    return list(zip(starts, ends, strict=False))


def fidget_rows(counted: list[dict] | None, events: list[dict]) -> list[list[tuple]]:
    """return one sequence of nudges for each rest of the hand after a mouse action, in counts. a
    hand moving while its owner reads is reading, which trains on its own.
    """
    if not counted or not events:
        return []
    moves = [event for event in counted if event["kind"] == "move"]
    times = [move["t"] for move in moves]
    actions = [event for event in events if event["kind"] in ACTION_KINDS]
    ends = [action["t"] for action in actions[1:]] + [events[-1]["t"]]
    spans = reading_spans(events)
    stretches = (
        resting_stretch(moves, times, action["t"], end)
        for action, end in zip(actions, ends, strict=True)
        if action["kind"] in RESTING_AFTER and not any(a < end and action["t"] < b for a, b in spans)
    )
    return [stretch for stretch in stretches if stretch]


def read_path_rows(events: list[dict]) -> list[list[tuple]]:
    """return the pointer while a passage was read, every READ_STEP_MS, as where it was against the
    passage, how far into the reading, and how many lines there were, then where it went next. a
    reader's hand follows the text, so the path is in the passage's own units, not the screen's.
    """
    moves = [event for event in events if event["kind"] == "move"]
    times = [move["t"] for move in moves]
    reads = [event for event in events if event["kind"] == "trial_read"]
    rows = []
    for layout in (event for event in events if event["kind"] == "read_layout"):
        read = next((event for event in reads if event["t"] > layout["t"]), None)
        if read is None or bisect.bisect_right(times, layout["t"]) == 0:
            continue
        box, lines = layout["passage"], math.log1p(len(layout["lines"])) / LOG_COUNT_SCALE

        def at(t: float, box: dict = box) -> tuple[float, float]:
            move = moves[bisect.bisect_right(times, t) - 1]
            return (move["x"] - box["x"]) / box["w"], (move["y"] - box["y"]) / box["h"]

        span, steps = read["t"] - layout["t"], []
        for step in range(int(span // READ_STEP_MS)):
            t = layout["t"] + step * READ_STEP_MS
            (u, v), (nu, nv) = at(t), at(t + READ_STEP_MS)
            steps.append(([u, v, step * READ_STEP_MS / span, lines], [(nu - u) * READ_SCALE, (nv - v) * READ_SCALE]))
        if steps:
            rows.append(steps)
    return rows


def reading_rows(events: list[dict]) -> list[tuple]:
    """return how long each passage took to read, given how many words it had."""
    return [
        ([log_size(event["words"])], [log_ms(event["read_ms"])]) for event in events if event["kind"] == "trial_read"
    ]


def report_rows(reports: list[tuple[int, int, int]]) -> list[list[tuple]]:
    """return chunks of how long the next report took, given how fast the hand was moving."""
    chunks, current, recent, gap = [], [], [], 0.0
    for before, after in pairwise(reports):
        waited = after[0] - before[0]
        if waited > REPORT_GAP_US or len(current) >= REPORT_CHUNK:
            if len(current) > 1:
                chunks.append(current)
            current, recent, gap = [], [], 0.0
            continue
        recent = [item for item in recent if after[0] - item[0] <= REPORT_WINDOW_US] + [after]
        counts = sum(math.hypot(item[1], item[2]) for item in recent)
        speed = math.log1p(counts) / LOG_SPEED_SCALE
        current.append(([speed, gap], [math.log1p(waited / 1000) / LOG_COUNT_SCALE]))
        gap = current[-1][1][0]
    return chunks


def segments(path: Path) -> dict:
    """return every behavior in one session, as rows ready to train on. reaches and drags are in
    mouse counts, so a session without raw input has none.
    """
    events = load(path)
    timeline = Timeline(events)
    counted = in_counts(path, events)
    found = pointer_actions(timeline, events, counted)
    mistakes, kinds, spatial = mistake_rows(events)
    found |= {
        "bursts": scroll_rows(events),
        "pauses": pause_rows(timeline, events),
        "mistakes": mistakes,
        "spatial": spatial,
        "holds": hold_rows(events),
        "chords": chord_rows(events),
        "modifier_clicks": modifier_click_rows(timeline, events),
        "entries": entry_rows(events),
        "fidgets": fidget_rows(counted, events),
        "reading": reading_rows(events),
        "read_paths": read_path_rows(events),
        "reports": report_rows([(t * 1000, dx, dy) for t, dx, dy in session_reports(path, events)]),
        "kinds": kinds,
    }
    return found
