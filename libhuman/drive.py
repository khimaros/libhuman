"""drive the simulated desktop. `App` acts instantly for tests, and `HumanApp` acts through a model.

every action of `HumanApp` is an intent planned by the rust core, the same one a device plays: the
core hands back chunks of events, and between them the player looks at the page and reports what it
saw, so autoplay exercises the fixes, new reaches, and giving up that a real host gets.
"""

import math
import time

PAGE_LOADED = "document.querySelector('.progress')?.hidden ?? true"
SCROLLERS = ".page,.sheet-scroll,.file-grid,.drill-pane"
SCROLL_MARGIN_PX = 60
NOTCH_PX = 100
MAX_SCROLL_ROUNDS = 40
SCROLL_SETTLE_MS = 120
SHELL_REPLY = "ok"
DIALOG = ".dialog-shade .dialog:not(#brief)"
ATTEMPTS = 4
# a drill trial counts as a step, as it does in training. the log records a frame two animation
# frames after a change, so the count is read after two more
SCREEN_STATE = """new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done([
  (document.querySelector('#checklist .current')?.textContent ?? '') + '#' + (document.querySelector('#drill')?.dataset.trial ?? ''),
  libhuman.drawn(),
]))))"""
STILL_POLL_MS = 40
PASSAGE = "#drill .drill-passage"
LINE_COUNT = """el => {
  const range = document.createRange();
  range.selectNodeContents(el);
  return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size;
}"""
# the terminal has readline keys, where ctrl+a moves to the start instead of selecting
CLEAR_KEYS = {None: ["Control+a", "Delete"], "terminal:line": ["Control+e", "Control+u"]}
UNDER_POINTER = "([x, y]) => document.elementFromPoint(x, y)?.closest('[data-target]')?.dataset.target ?? null"
BUTTONS = ("left", "middle", "right")
WHEEL_DELTA = 120
SYNCED_PX = 0.5

OVERFLOW = """([el, selector, margin]) => {
  const scroller = el.closest(selector);
  if (!scroller) return 0;
  const box = el.getBoundingClientRect(), view = scroller.getBoundingClientRect();
  if (box.top < view.top + margin) return box.top - view.top - margin;
  if (box.bottom > view.bottom - margin) return box.bottom - view.bottom + margin;
  return 0;
}"""


class Stopped(Exception):
    """the person watching closed the window."""


class Plan:
    """actions on one clock, so nothing can drift against anything else."""

    def __init__(self):
        self.actions: list[tuple] = []
        self.now = 0.0

    def wait(self, ms: float) -> "Plan":
        self.now += max(ms, 0.0)
        return self

    def add(self, kind: str, *args) -> "Plan":
        self.actions.append((self.now, kind, *args))
        return self

    def path(self, points: list[tuple]) -> "Plan":
        for wait, x, y in points:
            self.wait(wait).add("move", x, y)
        return self


def as_plan(events: list[tuple]) -> Plan:
    """turn a chunk from the core into actions on one clock. a move goes to its absolute pixels, and
    a wait is the hand staying put.
    """
    plan = Plan()
    for wait, kind, *rest in events:
        plan.wait(wait)
        if kind == "move":
            plan.add("move", rest[2], rest[3])
        elif kind in ("down", "up"):
            plan.add(kind, BUTTONS[rest[0]], rest[1])
        elif kind == "wheel":
            plan.add("wheel", WHEEL_DELTA * rest[0])
        else:
            plan.add(kind, *rest)
    return plan


def middle(box: dict) -> tuple[float, float, float, float]:
    """return a page box as the core's target: its middle and its size."""
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, box["width"], box["height"]


def chord_keys(key: str) -> list[str]:
    return key.split("+") if len(key) > 1 else [key]


def inside(x: float, y: float, box: dict) -> bool:
    return box["x"] <= x <= box["x"] + box["width"] and box["y"] <= y <= box["y"] + box["height"]


class App:
    """the moves solvers can make. each primitive here is instant, and the rest build on them."""

    def __init__(self, page):
        self.page = page

    def target(self, name):
        return self.page.locator(f"[data-target='{name}']")

    def params(self, path):
        return self.page.evaluate(f"libhuman.params.{path}")

    def world(self, path):
        return self.page.evaluate(f"libhuman.world.{path}")

    def settle(self):
        self.page.wait_for_function(PAGE_LOADED)

    def text(self, selector):
        return self.page.locator(selector).inner_text()

    def value(self, name):
        return self.target(name).input_value()

    def click(self, name, button="left", keys=None):
        self.target(name).click(button=button, modifiers=keys or None)

    def double_click(self, name):
        self.target(name).dblclick()

    def hold(self, name, ms):
        box = self.target(name).bounding_box()
        self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        self.page.mouse.down()
        self.page.wait_for_timeout(ms)
        self.page.mouse.up()

    def hold_key(self, key, ms):
        self.page.keyboard.down(key)
        self.page.wait_for_timeout(ms)
        self.page.keyboard.up(key)

    def fill(self, name, text):
        self.target(name).fill(text)

    def select(self, name, value):
        self.target(name).select_option(value)

    def press(self, key):
        self.page.keyboard.press(key)

    def rest(self, name, ms):
        """wait about ms for a target to show up, then click it."""
        self.target(name).wait_for(state="visible")
        self.click(name)

    def read(self, name, words):
        """read a passage of this many words, then click a target."""
        self.click(name)

    def drag_points(self, name, x, y, drop=None, keys=()):
        box = self.target(name).bounding_box()
        self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 10)
        for key in keys:
            self.page.keyboard.down(key)
        self.page.mouse.down()
        self.page.mouse.move(x, y, steps=8)
        self.page.mouse.up()
        for key in reversed(keys):
            self.page.keyboard.up(key)

    def drag(self, name, to, keys=()):
        end = self.target(to).bounding_box()
        self.drag_points(name, end["x"] + 40, end["y"] + 30, end, keys)

    def show(self, app):
        if self.page.evaluate("libhuman.desktop.active?.id") != app:
            self.click(f"dock:{app}")

    def go(self, url):
        self.show("browser")
        self.fill("browser:address", url)
        self.press("Enter")
        self.settle()

    def run(self, command):
        self.show("terminal")
        self.fill("terminal:line", command)
        self.press("Enter")

    def note(self, name, text):
        self.show("notes")
        self.fill("notes:name", name)
        self.fill("notes:text", text)
        self.click("notes:save")

    def mail(self, to, subject, body):
        self.go("mail.example/compose")
        self.fill("mail:to", to)
        self.fill("mail:subject", subject)
        self.fill("mail:body", body)
        self.click_and_settle("mail:send")

    def click_and_settle(self, name):
        self.click(name)
        self.settle()

    def snap(self, app, x):
        self.show(app)
        self.drag_points(f"window:{app}:titlebar", x, 500)


class HumanApp(App):
    """acts through the model, in real time. speed above 1 shortens every wait, for tests."""

    def __init__(self, page, model, speed=1.0, stop=lambda: False):
        super().__init__(page)
        self.model = model
        self.finished = time.monotonic()
        self.speed = speed
        self.stop = stop
        # nowhere until the first move, so the core starts the pointer where one first shows up
        self.x, self.y = None, None
        self.pressed = False
        self.seen_step = ""

    def pause(self, ms):
        """wait through playwright, as a plain sleep would stop screen frames from arriving."""
        if self.stop():
            raise Stopped
        if ms >= 1:
            self.page.wait_for_timeout(ms)

    def wait(self, ms):
        self.pause(ms / self.speed)

    def follow(self, points):
        """keep to the path's clock. each move costs time of its own, so waiting a fixed time between
        them would stretch the path, and a late point is dropped to catch up.
        """
        self.execute(Plan().path(points))

    def execute(self, plan):
        """play a plan against one clock. only a late move may be dropped, because the next one
        covers it.
        """
        started, actions = time.monotonic(), plan.actions
        for index, (at, kind, *args) in enumerate(actions):
            ahead = at / self.speed - (time.monotonic() - started) * 1000
            if kind == "move" and ahead < 0 and index + 1 < len(actions) and actions[index + 1][1] == "move":
                continue
            self.pause(ahead)
            getattr(self, f"do_{kind}")(*args)

    def perform(self, chunk, look=None):
        """play an intent's chunks, reporting what is seen at each glance, and return how it ended."""
        events, then = chunk
        while True:
            self.execute(as_plan(events))
            if then != "glance":
                self.finished = time.monotonic()
                return then
            self.model.observe(**(look() if look else self.seen()))
            events, then = self.model.next()

    def seen(self):
        """return where the pointer is, once anything has moved it."""
        return {} if self.x is None else {"pointer": (self.x, self.y)}

    def looking(self, locator, name=None):
        """return a look at a target: where the pointer is, where the target is now or that it is
        gone, and whether something covers it under the pointer. with a button down only the pointer
        counts, because the target is being carried.
        """

        def look():
            facts = self.seen()
            if self.pressed:
                return facts
            box = locator.bounding_box() if locator.count() else None
            facts["target"] = middle(box) if box else None
            if box and name and self.x is not None and inside(self.x, self.y, box):
                facts["on_target"] = self.under_pointer(self.x, self.y) == name
            return facts

        return look

    def sync(self):
        """tell the core where the pointer is, after anything that moved it outside an intent."""
        x, y = self.model.position()
        if self.x is not None and math.hypot(x - self.x, y - self.y) > SYNCED_PX:
            self.model.set_position(self.x, self.y)

    def do_move(self, x, y):
        self.page.mouse.move(x, y)
        self.x, self.y = x, y

    def do_down(self, button, count):
        self.page.mouse.down(button=button, click_count=count)
        self.pressed = True

    def do_up(self, button, count):
        self.page.mouse.up(button=button, click_count=count)
        self.pressed = False

    def do_wheel(self, amount):
        self.page.mouse.wheel(0, amount)

    def do_key_down(self, key):
        self.key("down", key)

    def do_key_up(self, key):
        self.key("up", key)

    def do_wait(self):
        """nothing to do: the time already passed on the plan's clock."""

    def begin(self):
        """look at the page before acting, and return what the core needs to pause as a person
        does: how long since the last action ended, counting the look, whether a new step began,
        and how much appeared. waits run faster in tests, so the idle time is in the model's time.
        """
        step, shown = self.page.evaluate(SCREEN_STATE)
        idle = (time.monotonic() - self.finished) * 1000 * self.speed
        pace = {"idle_ms": idle, "new_step": step != self.seen_step, "shown": shown}
        self.seen_step = step
        self.sync()
        return pace

    def click_on(self, locator):
        pace = self.begin()
        self.perform(self.model.click(*middle(locator.bounding_box()), **pace), self.looking(locator))

    def attend(self):
        """deal with anything that interrupted the work, then carry on."""
        dialog = self.page.locator(f"{DIALOG} button")
        if dialog.count():
            self.click_on(dialog.first)
            return
        toast = self.target("toast:chat")
        if toast.count():
            self.click_on(toast)
            self.page.wait_for_selector("[data-target='chat:message']")
            self.type_into("chat:message", SHELL_REPLY)
            self.press_key("Enter")

    def scroll_to(self, locator):
        """wheel until the target is in view, running a little long now and then as people do. the
        core moves the hand into the pane first, which the user's pauses count as scrolling, and
        only the first round pauses.
        """
        for round_index in range(MAX_SCROLL_ROUNDS):
            overflow = locator.evaluate(
                OVERFLOW.replace("([el, selector, margin])", "(el, [selector, margin])"), [SCROLLERS, SCROLL_MARGIN_PX]
            )
            if overflow == 0:
                return
            pace = self.begin() if round_index == 0 else {}
            pane = middle(self.page.locator(SCROLLERS).filter(has=locator).first.bounding_box())
            notches = max(math.ceil(abs(overflow) / NOTCH_PX), 1)
            self.perform(self.model.wheel(notches if overflow > 0 else -notches, pane=pane, **pace))
            self.wait(SCROLL_SETTLE_MS)

    def prepare(self, name):
        """get a target ready: clear interruptions, bring its window forward, and scroll to it."""
        self.attend()
        locator = self.target(name)
        locator.wait_for(state="visible")
        window = locator.evaluate("el => el.closest('.window')?.dataset.app ?? null")
        if window:
            self.show(window)
        self.scroll_to(locator)
        return self.still_box(locator)

    def still_box(self, locator):
        """look until the target stops moving. this is real time, as pages do not run faster."""
        box = None
        while True:
            seen = locator.bounding_box()
            if seen == box:
                return box
            box = seen
            self.pause(STILL_POLL_MS)

    def under_pointer(self, x, y):
        return self.page.evaluate(UNDER_POINTER, [x, y])

    def attempt(self, name, start):
        """look, start an intent at the target, and play it, starting over from a fresh look if the
        core gave it up because something got in the way.
        """
        for _ in range(ATTEMPTS):
            box = self.prepare(name)
            pace = self.begin()
            if self.perform(start(middle(box), pace), self.looking(self.target(name), name)) != "lost":
                return
        raise RuntimeError(f"could not reach {name}")

    def click(self, name, button="left", clicks=1, keys=None):
        number = BUTTONS.index(button)
        click = self.model.click
        self.attempt(name, lambda target, pace: click(*target, button=number, clicks=clicks, keys=keys, **pace))

    def double_click(self, name):
        self.click(name, clicks=2)

    def real_time(self, action):
        """run at the speed of the page, because a cue on it fills in real time at any speed."""
        speed, self.speed = self.speed, 1.0
        try:
            action()
        finally:
            self.speed = speed

    def hold(self, name, ms):
        self.real_time(lambda: self.attempt(name, lambda target, pace: self.model.hold(*target, ms, **pace)))

    def hold_key(self, key, ms):
        self.real_time(lambda: self.perform(self.model.hold_key(key, ms, **self.begin())))

    def rest(self, name, ms):
        """leave the hand on the mouse while the target is on its way, nudging it now and then."""
        self.sync()
        self.real_time(lambda: self.perform(self.model.rest(ms)))
        super().rest(name, ms)

    def read(self, name, words):
        """read the passage for as long as the model takes, the hand moving as it does while reading."""
        text = self.page.locator(PASSAGE)
        box, lines = text.bounding_box(), text.evaluate(LINE_COUNT)
        self.sync()
        self.perform(self.model.read_words(box["x"], box["y"], box["width"], box["height"], lines, words))
        super().read(name, words)

    def key(self, action, key):
        if len(key) > 1 or key.isascii():
            (self.page.keyboard.down if action == "down" else self.page.keyboard.up)(key)
        elif action == "down":
            self.page.keyboard.insert_text(key)

    def type_text(self, text, terminal=False):
        self.perform(self.model.type(text, terminal, **self.begin()))

    def focused(self):
        return self.page.evaluate("document.activeElement?.dataset?.target ?? null")

    def type_into(self, name, text):
        """click, clear, type, and read it back, because a person sees what went wrong."""
        for _ in range(ATTEMPTS):
            self.click(name)
            if self.focused() != name:
                continue
            for key in CLEAR_KEYS.get(name, CLEAR_KEYS[None]):
                self.press_key(key)
            self.type_text(text, name == "terminal:line")
            if self.value(name) == text:
                return
        raise RuntimeError(f"could not type into {name}")

    def fill(self, name, text):
        self.type_into(name, text)

    def press_key(self, key):
        self.perform(self.model.chord(chord_keys(key), **self.begin()))

    def press(self, key):
        self.press_key(key)

    def select(self, name, value):
        self.click(name)
        self.target(name).select_option(value)
        self.press_key("Escape")

    def drag_points(self, name, x, y, drop=None, keys=()):
        area = (drop["width"], drop["height"]) if drop else (0, 0)
        self.attempt(name, lambda target, pace: self.model.drag(*target, x, y, *area, keys=list(keys), **pace))

    def drag(self, name, to, keys=()):
        self.scroll_to(self.target(to))
        super().drag(name, to, keys)
