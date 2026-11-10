"""libhuman for python. this loads the rust core, so python runs the same code as rust and go, and
all three give the same output for a seed.

    import human

    model = human.load("data/trained.json", seed=7)
    path = model.reach(0, 0, 900, 400, width=80, height=30)

load "heuristic" instead for the hand tuned backend, which needs no model file. the calls are the
same, and a trained model uses the heuristic for anything it has no network for.
"""

import ctypes
import json
import os
from pathlib import Path

LIBRARY_ENV = "LIBHUMAN_LIBRARY"
LIBRARY = Path(__file__).resolve().parent.parent / "target" / "release" / "libhuman.so"


def _library() -> ctypes.CDLL:
    path = Path(os.environ.get(LIBRARY_ENV, LIBRARY))
    if not path.exists():
        raise ImportError(f"{path} is missing. run make core")
    library = ctypes.CDLL(str(path))
    library.libhuman_load.argtypes = [ctypes.c_char_p, ctypes.c_uint64]
    library.libhuman_load.restype = ctypes.c_void_p
    library.libhuman_load_text.argtypes = [ctypes.c_char_p, ctypes.c_uint64]
    library.libhuman_load_text.restype = ctypes.c_void_p
    library.libhuman_free.argtypes = [ctypes.c_void_p]
    library.libhuman_free.restype = None
    library.libhuman_call.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    library.libhuman_call.restype = ctypes.c_void_p
    library.libhuman_string_free.argtypes = [ctypes.c_void_p]
    library.libhuman_string_free.restype = None
    return library


_core = _library()


class Model:
    """a loaded model. a seed gives the same sequence of output in every language."""

    def __init__(self, handle: int):
        if not handle:
            raise ValueError("the model could not be loaded")
        self._handle = handle

    def __del__(self):
        if getattr(self, "_handle", None):
            _core.libhuman_free(self._handle)
            self._handle = None

    def call(self, method: str, **arguments):
        """run one primitive in the core, the way every binding does."""
        request = json.dumps({"method": method, **arguments}).encode()
        reply = _core.libhuman_call(self._handle, request)
        try:
            answer = json.loads(ctypes.string_at(reply))
        finally:
            _core.libhuman_string_free(reply)
        if "error" in answer:
            raise ValueError(answer["error"])
        return answer["ok"]

    def reach(self, x0, y0, x1, y1, width, height) -> list[tuple]:
        """return (wait_ms, x, y) along a reach, ending exactly on the target."""
        path = self.call("reach", x0=x0, y0=y0, x1=x1, y1=y1, width=width, height=height)
        return [tuple(point) for point in path]

    def stroke(self, x0, y0, x1, y1, ms) -> list[tuple]:
        return [tuple(point) for point in self.call("stroke", x0=x0, y0=y0, x1=x1, y1=y1, ms=ms)]

    def press_offset(self, width, height) -> tuple[float, float]:
        return tuple(self.call("press_offset", width=width, height=height))

    def click_times(self, width, height, button=0) -> tuple[float, float]:
        return tuple(self.call("click_times", width=width, height=height, button=button))

    def double_gap(self, width) -> float:
        return self.call("double_gap", width=width)

    def double_times(self, width) -> tuple[float, float, float]:
        """return a double click's first hold, the time up between its presses, and its second hold,
        for a caller that sends the presses itself. they fit the host's double click window.
        """
        return tuple(self.call("double_times", width=width))

    def drag_times(self, distance, width, height) -> tuple[float, float, float]:
        return tuple(self.call("drag_times", distance=distance, width=width, height=height))

    def hold_time(self, wanted, key=False) -> float:
        return self.call("hold_time", wanted=wanted, key=key)

    def cue_reaction(self, key=False) -> float:
        return self.call("cue_reaction", key=key)

    def pause(self, before, after, shown=0, new_step=False) -> float:
        return self.call("pause", before=before, after=after, shown=shown, new_step=new_step)

    def scroll(self, notches) -> list[float]:
        return self.call("scroll", notches=notches)

    def typing(self, text, terminal=False) -> list[tuple]:
        """return (at_ms, "down" or "up", key), always ending with exactly this text."""
        return [tuple(event) for event in self.call("typing", text=text, terminal=terminal)]

    def set_mistake_rate(self, rate) -> None:
        self.call("set_mistake_rate", rate=rate)

    def configure(self, **settings) -> None:
        """adjust the host: gain, screen_width, desk_width, wpm, variance, and the rest of `Tuning`.
        a gain starts the learned curve over, flat at that gain.
        """
        self.call("configure", settings=settings)

    def set_position(self, x, y, keep_rest=False) -> None:
        """say where the pointer was put from outside, in pixels, so the next plan starts from there.
        it teaches nothing about the host. keep_rest leaves the point a resting hand fidgets around,
        for a nudge that was cut short.
        """
        self.call("set_position", x=x, y=y, keep_rest=keep_rest)

    def see(self, x, y) -> None:
        """say where the pointer was seen. the host's curve learns how far the reports sent since
        the last sighting went, and the next plan starts from here.
        """
        self.call("see", x=x, y=y)

    def played(self, count) -> None:
        """say only the first count reports of the last plan went out, after cutting it short."""
        self.call("played", count=count)

    def gain_curve(self) -> list[list[float]]:
        """return [counts per ms, pixels per count] as learned from sightings so far."""
        return self.call("gain_curve")

    def note_desk(self, dx, dy) -> None:
        """say the mouse moved on its desk by counts the model did not plan, such as live input.
        the next sighting then only says where the pointer is.
        """
        self.call("note_desk", dx=dx, dy=dy)

    def key_report(self, report, idle_ms, live=False) -> list[tuple]:
        """take one keyboard report as it arrives, and return (wait_ms, report) steps to send.

        idle_ms is the time since the last step went out. the steps may add a mistake and its
        repair, and the host always ends with what was sent. live passes the report through as is,
        while keeping track of what is held.
        """
        steps = self.call("key_report", report=list(report), idle_ms=idle_ms, live=live)
        return [tuple(step) for step in steps]

    def position(self) -> list[float]:
        return self.call("position")

    def move_to(self, x, y, width, height, carrying=False) -> list[tuple]:
        """return (wait_ms, dx, dy, px, py) reports from the tracked position to a target: whole
        counts, and the pixels the host's curve expects each to move the pointer.

        to change target partway, stop sending, call played with how many went out, and call this
        again. carrying means a button is down, so the hand cannot lift or miss.
        """
        reports = self.call("move_to", x=x, y=y, width=width, height=height, carrying=carrying)
        return [tuple(report) for report in reports]

    def move_direct(self, x, y, counts, report_ms) -> list[tuple]:
        """return plain reports straight to a point, at most counts an axis every report_ms, for live
        input that should not be humanized.
        """
        return [tuple(report) for report in self.call("move_direct", x=x, y=y, counts=counts, report_ms=report_ms)]

    def correct(self, seen_x, seen_y, x, y, width, height) -> list[tuple]:
        """react to a look at the screen. the caller finds the pointer. this takes that as a
        sighting and returns the reports that fix a miss of the target, or none when the hand
        presses from there: always fixed from outside it, and from inside as the recorded user did.
        """
        arguments = {"seen_x": seen_x, "seen_y": seen_y, "x": x, "y": y, "width": width, "height": height}
        return [tuple(report) for report in self.call("correct", **arguments)]

    def settle(self) -> float:
        """return the wait between stopping and pressing."""
        return self.call("settle")

    def click_drift(self) -> list[int]:
        """return the counts a hand moves during a press, usually none."""
        return self.call("click_drift")

    def scroll_steps(self, notches) -> list[tuple]:
        """return (wait_ms, notch, dx, dy) for a signed scroll, with overscroll and hand drift."""
        return [tuple(step) for step in self.call("scroll_steps", notches=notches)]

    def read_time(self, words) -> float:
        """return how long reading a passage of this many words takes, in ms."""
        return self.call("read_time", words=words)

    def read_path(self, x0, y0, left, top, width, height, lines, ms) -> list[tuple]:
        """return (wait_ms, x, y) for the pointer while a passage at left, top, width, height with
        this many lines is read for ms, from x0, y0. a hand that keeps still stays put.
        """
        passage = {"left": left, "top": top, "width": width, "height": height}
        return [tuple(p) for p in self.call("read_path", x0=x0, y0=y0, lines=lines, ms=ms, **passage)]

    def read(self, left, top, width, height, lines, ms) -> list[tuple]:
        """return reports that move the pointer as a reader's hand does over a passage for ms."""
        passage = {"left": left, "top": top, "width": width, "height": height}
        return [tuple(report) for report in self.call("read", lines=lines, ms=ms, **passage)]

    def fidget(self) -> list[tuple]:
        """return the reports of one nudge of a resting hand. the first wait is the time since the last."""
        return [tuple(report) for report in self.call("fidget")]

    def _chunk(self, method: str, **arguments) -> tuple[list[tuple], str]:
        known = {name: value for name, value in arguments.items() if value is not None}
        answer = self.call(method, **known)
        return [tuple(event) for event in answer["events"]], answer["then"]

    def move(self, x, y, width, height, keys=None, **pace) -> tuple[list[tuple], str]:
        """start reaching a target around x, y without pressing it, and return the first chunk.

        every intent returns (events, then). an event is (wait_ms, kind, ...): ("move", dx, dy, x, y)
        in counts and the absolute pixels after it, ("down" or "up", button, count), ("wheel",
        notches), ("key_down" or "key_up", key), or ("wait",). then is "glance" where a person would
        look, so call observe with what was seen and next for the rest, "done", or "lost".

        pace is optional: idle_ms since the last chunk finished, counting any thinking, new_step when
        a new step of the task began, and shown for how much just appeared. with idle_ms the first
        event waits what is left of the user's pause between the last kind of action and this one.

        keys, on any pointer intent, are modifiers such as ["Control"] held through it, for a
        ctrl+click or a super+drag. they go down during the reach and come up after the release.
        """
        return self._chunk("move", x=x, y=y, width=width, height=height, keys=keys, **pace)

    def click(self, x, y, width, height, button=0, clicks=1, keys=None, **pace) -> tuple[list[tuple], str]:
        box = {"x": x, "y": y, "width": width, "height": height}
        return self._chunk("click", **box, button=button, clicks=clicks, keys=keys, **pace)

    def drag(
        self, x, y, width, height, to_x, to_y, drop_width=0, drop_height=0, keys=None, **pace
    ) -> tuple[list[tuple], str]:
        """grip a target near its top, carry it to to_x, to_y, and let go over a drop area that size."""
        drop = {"to_x": to_x, "to_y": to_y, "drop_width": drop_width, "drop_height": drop_height}
        return self._chunk("drag", x=x, y=y, width=width, height=height, **drop, keys=keys, **pace)

    def hold(self, x, y, width, height, ms, keys=None, **pace) -> tuple[list[tuple], str]:
        return self._chunk("hold", x=x, y=y, width=width, height=height, ms=ms, keys=keys, **pace)

    def wheel(self, notches, pane=None, **pace) -> tuple[list[tuple], str]:
        """turn the wheel by signed notches, positive scrolling down, with overscroll and drift. a
        pane given as (x, y, width, height) around its middle is moved into first if the hand is
        outside it.
        """
        box = dict(zip(("x", "y", "width", "height"), pane, strict=True)) if pane else {}
        return self._chunk("wheel", notches=notches, **box, **pace)

    def type(self, text, terminal=False, mistakes=True, **pace) -> tuple[list[tuple], str]:
        return self._chunk("type", text=text, terminal=terminal, mistakes=mistakes, **pace)

    def hold_key(self, key, ms, **pace) -> tuple[list[tuple], str]:
        return self._chunk("hold_key", key=key, ms=ms, **pace)

    def chord(self, keys, **pace) -> tuple[list[tuple], str]:
        """press keys together, such as ["Control", "l"]: the last is tapped while the rest are held."""
        return self._chunk("chord", keys=list(keys), **pace)

    def find_pointer(self, **pace) -> tuple[list[tuple], str]:
        """nudge a pointer whose place is unknown until it is seen: observe it after each glance."""
        return self._chunk("find_pointer", **pace)

    def rest(self, ms, since_key_ms=None, since_mouse_ms=None) -> tuple[list[tuple], str]:
        """leave the hand resting for ms, nudging the mouse unless it is on the keys: whichever
        input went last, if given, or else the last intent.
        """
        return self._chunk("rest", ms=ms, since_key_ms=since_key_ms, since_mouse_ms=since_mouse_ms)

    def held(self, ms) -> tuple[list[tuple], str]:
        """keep the hand on a button the caller pressed and still holds, wavering for ms as the
        user's held presses did. call it again for as long as the button stays down.
        """
        return self._chunk("held", ms=ms)

    def read_words(self, left, top, width, height, lines, words) -> tuple[list[tuple], str]:
        """read a passage of this many words, the hand moving over it as a reader's does."""
        passage = {"left": left, "top": top, "width": width, "height": height}
        return self._chunk("read_words", lines=lines, words=words, **passage)

    def next(self) -> tuple[list[tuple], str]:
        """return the next chunk of the intent under way, reacting to what was observed."""
        return self._chunk("next")

    def observe(self, **facts) -> None:
        """report what was seen since the last chunk: pointer=(x, y), target=(x, y, width, height) or
        None once it is gone, on_target=False when something else is under the pointer, or
        taken_over=count when a person took the mouse after count events of the last chunk.
        """
        self.call("observe", **facts)

    def network(self, name, inputs) -> list[dict]:
        """step one network through a sequence, for checking it against training."""
        return self.call("network", name=name, inputs=inputs)


def load(path, seed: int = 0) -> Model:
    """load an exported model file."""
    return Model(_core.libhuman_load(str(path).encode(), seed))


def from_export(exported: dict, seed: int = 0) -> Model:
    """load a model from the contents of an exported file."""
    return Model(_core.libhuman_load_text(json.dumps(exported).encode(), seed))
