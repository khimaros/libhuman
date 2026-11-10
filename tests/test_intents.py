"""end-to-end tests of whole intents: a caller starts one, plays its events, and reports what it saw.

every intent must work the same on both backends, and a caller that never looks still gets a whole
primitive. events carry absolute pixels as well as counts, so a caller can play either.
"""

import math
import random
import statistics
import unittest

import human
from tests.test_core import MIXTURES, SHAPES, random_weights
from tests.test_e2e import apply_keys
from tests.test_heuristic import (
    FAR_LOG_MS,
    PASSAGE,
    READ_FROM,
    READ_LINES,
    READ_MARGIN,
    SEED,
    heuristic,
    trained_mover,
)

# a button in the middle of the screen, as (middle x, middle y, width, height), reached from afar
BUTTON = (900.0, 500.0, 60.0, 44.0)
START = (200.0, 200.0)
MOVED = (1400.0, 900.0, 60.0, 44.0)
OUTSIDE_PX = 80.0
DROP_AT = (1500.0, 300.0)
DROP_AREA = (200.0, 120.0)
DROP_PX = 16.0
MAX_DOUBLE_GAP_MS = 500
HOLD_MS, HOLD_SLACK = 2000.0, 0.5
NOTCHES = -7
TEXT = "the order ships at noon"
CUT_AT = 5
# the user's 168 recorded shortcuts: median ms from the modifier going down to the key, and from
# the key coming up to the modifier, which always came up after it. no wait ran past 3 s
RECORDED_CHORD_LEAD_MS, RECORDED_CHORD_LAG_MS = 333, 103
CHORD_DRAWS, CHORD_ERROR = 400, 0.2
MAX_CHORD_MS = 3000
# the user's 116 recorded double clicks: median first hold, time up between the presses, and second
# hold. the button was never up less than 26 ms, and a host reads less as one long press
RECORDED_DOUBLE_MS = (89, 58, 125)
MIN_DOUBLE_UP_MS, MAX_DOUBLE_GAP_MS = 25, 500
DOUBLE_DRAWS, DOUBLE_ERROR = 300, 0.2
REST_MS = 30000.0
READ_WORDS = 40
LONG_REST_MS, LEASH_PX = 120000.0, 4.0
# no recorded rest ran past 19 s, so nothing says a hand still nudges after that
LONGEST_RECORDED_REST_MS = 20000
FOREVER_MS, PAUSE_DRAWS = 1e9, 60
MAX_FIND_NUDGE_MS, SEEN = 1500.0, (640.0, 400.0)
# a pointer pinned at an edge shows little or nothing, so the search must leave the edge
SCREEN, INWARD_PX = (2560, 1440), 20
SHORT_DOUBLE_WINDOW_MS = 400
# training splits scrolling into bursts at gaps over 700 ms, so no notch in one waits longer
BURST_GAP_MS, SCROLL_DRAWS = 700, 50
# the user's 12 recorded presses with a modifier held: median ms from the modifier going down to the
# press, and from the release to the modifier coming up
RECORDED_MODIFIER_LEAD_MS, RECORDED_MODIFIER_LAG_MS = 268, 175
MODIFIER_DRAWS, MODIFIER_ERROR, MAX_MODIFIER_MS = 400, 0.25, 3000
# a pointer seen for the first time comes in from outside, so it shows up just inside an edge
EDGE_SLACK_PX, ENTRY_DRAWS = 40, 20
RESTING_SHARE = (0.25, 0.5)
ACCENT_DRAWS, HESITATION_RATIO = 60, 1.5
# training cuts a reach at any pause over 800 ms, so no gap between its strokes is longer. the
# report after a gap carries its own step of motion as well
PLAN_PAUSE_MS, STEP_SLACK_MS, REACH_DRAWS = 800, 20, 20
# the user's 159 recorded drags never waited past 6.7 s to move or to let go, and their 38 recorded
# holds never lasted past 1.65 times the cue
MAX_DRAG_WAIT_MS, MAX_HOLD_SHARE = 5000, 2.0
# the user's 4607 recorded strokes strayed past 1.43 times their length from where they ended only
# once in a hundred. a stroke the network keeps turning back on must stay near its reach. the core
# keeps each stroke within 1.5 times its length of where it lands, and the plan lands it off the
# target, so the whole reach gets more room
BACKWARD_SHARE, MAX_STRAY = -1.0, 2.5
# no recorded stroke's last step covered more than 0.39 of it. one that lags behind must still not
# jump onto its end
LAGGING_SHARE, MAX_LAST_SHARE, STROKE_MS = 0.3, 0.4, 400.0
# 20 of the user's 22 recorded mouse holds on the hold drill moved the pointer while the button was
# down, in bursts with a median of 604 ms still between them, and none strayed past 221 counts
LONG_HOLD_MS, MAX_HOLD_STRAY_PX, WAVER_DRAWS = 5000.0, 230.0, 10
# the same holds let go a median 439 ms after the bar turned green, and 454 with the space key, never
# sooner than 283 ms
RECORDED_CUE_MOUSE_MS, RECORDED_CUE_KEY_MS = 439, 454
MIN_CUE_REACTION_MS, CUE_DRAWS, CUE_ERROR = 280, 400, 0.1


def finished(model, first):
    """play an intent to its end without looking, and return all of its events and how it ended."""
    events, then = first
    while then == "glance":
        more, then = model.next()
        events = events + more
    return events, then


def key_downs(events):
    return [event[2] for event in events if event[1] == "key_down"]


def backends():
    return {"heuristic": heuristic(), "trained": trained_mover()}


def trained_pauser(seed):
    rng = random.Random(1)
    models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan", "pauses")}
    return human.from_export({"models": models}, seed)


def far_models(name, outputs, value=FAR_LOG_MS):
    """return a pointer, a plan, and a network whose every component draws this value for these
    outputs, far past anything recorded, to show the core still keeps them in bounds.
    """
    rng = random.Random(1)
    models = {each: random_weights(rng, *SHAPES[each]) for each in dict.fromkeys(("pointer", "plan", name))}
    width = 1 + 2 * SHAPES[name][1]
    for mixture in range(MIXTURES):
        for output in outputs:
            models[name]["head.bias"][mixture * width + 1 + output] = value
    return models


def started(model):
    model.set_position(*START)
    return model


def moves(events):
    return [event for event in events if event[1] == "move"]


def kinds(events):
    return [event[1] for event in events if event[1] != "move"]


def inside(point, box, slack=0.0):
    x, y, width, height = box
    return abs(point[0] - x) <= width / 2 + slack and abs(point[1] - y) <= height / 2 + slack


def last_point(events):
    move = moves(events)[-1]
    return move[4], move[5]


def timed(events):
    """turn waits into times from the start, as (at, action, key) for the key helpers."""
    at, out = 0.0, []
    for event in events:
        at += event[0]
        if event[1] in ("key_down", "key_up"):
            out.append((at, event[1][4:], event[2]))
    return out


class ClickTest(unittest.TestCase):
    def test_a_click_that_never_looks_reaches_presses_and_lets_go(self):
        for name, model in backends().items():
            with self.subTest(name):
                events, then = started(model).click(*BUTTON)
                self.assertEqual(then, "glance")
                self.assertTrue(inside(last_point(events), BUTTON))
                events, then = model.next()
                self.assertEqual(then, "done")
                self.assertEqual(kinds(events)[:2], ["down", "up"])
                self.assertEqual([event[2:] for event in events if event[1] == "down"], [(0, 1)])
                self.assertEqual(events[-1][1], "wait")

    def test_a_seed_repeats_a_whole_click(self):
        def play(seed):
            model = started(heuristic(seed))
            return [model.click(*BUTTON), model.next()]

        self.assertEqual(play(SEED), play(SEED))
        self.assertNotEqual(play(SEED), play(SEED + 1))

    def test_each_move_says_where_the_pointer_is_after_it(self):
        for name, model in backends().items():
            with self.subTest(name):
                events, _ = started(model).click(*BUTTON)
                self.assertEqual(last_point(events), tuple(model.position()))

    def test_a_pointer_seen_outside_the_target_is_fixed_before_pressing(self):
        for name, model in backends().items():
            with self.subTest(name):
                started(model).click(*BUTTON)
                model.observe(pointer=(BUTTON[0] + OUTSIDE_PX, BUTTON[1]))
                events, then = model.next()
                self.assertEqual((then, kinds(events)), ("glance", []))
                self.assertTrue(inside(last_point(events), BUTTON))
                model.observe(pointer=last_point(events))
                self.assertIn("down", kinds(model.next()[0]))

    def test_a_target_that_moved_is_reached_again(self):
        model = started(heuristic())
        model.click(*BUTTON)
        model.observe(target=MOVED)
        events, then = model.next()
        self.assertEqual(then, "glance")
        self.assertTrue(inside(last_point(events), MOVED))
        self.assertEqual(model.next()[1], "done")

    def test_a_target_that_is_gone_or_covered_is_given_up(self):
        for fact in ({"target": None}, {"on_target": False}):
            with self.subTest(fact):
                model = started(heuristic())
                model.click(*BUTTON)
                model.observe(**fact)
                self.assertEqual(model.next(), ([], "lost"))
                with self.assertRaises(ValueError):
                    model.next()

    def test_a_double_click_counts_its_second_press_soon_after_the_first(self):
        model = started(heuristic())
        model.click(*BUTTON, clicks=2)
        events, _ = model.next()
        self.assertEqual([event[2:] for event in events if event[1] == "down"], [(0, 1), (0, 2)])
        ups = [index for index, event in enumerate(events) if event[1] == "up"]
        second = next(index for index, event in enumerate(events) if event[1:] == ("down", 0, 2))
        self.assertLess(sum(event[0] for event in events[ups[0] + 1 : second + 1]), MAX_DOUBLE_GAP_MS)

    def test_a_double_click_is_timed_from_the_users_double_clicks(self):
        def presses(model):
            started(model).click(*BUTTON, clicks=2)
            events = [event for event in model.next()[0] if event[1] in ("down", "up")]
            return [event[0] for event in events[1:]]

        drawn = [presses(heuristic(seed)) for seed in range(DOUBLE_DRAWS)]
        rng = random.Random(1)
        models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan", "doubles")}
        trained = [presses(human.from_export({"models": models}, seed)) for seed in range(DOUBLE_DRAWS)]
        for name, times in (("heuristic", drawn), ("trained", trained)):
            with self.subTest(name):
                self.assertGreaterEqual(min(up for _, up, _ in times), MIN_DOUBLE_UP_MS)
                self.assertLess(max(first + up for first, up, _ in times), MAX_DOUBLE_GAP_MS)
        for index, recorded in enumerate(RECORDED_DOUBLE_MS):
            self.assertLess(abs(statistics.median(row[index] for row in drawn) / recorded - 1), DOUBLE_ERROR)

    def test_a_caller_that_presses_itself_gets_double_click_times(self):
        for seed in range(DOUBLE_DRAWS):
            first, up, second = heuristic(seed, double_click_ms=SHORT_DOUBLE_WINDOW_MS).double_times(BUTTON[2])
            self.assertGreaterEqual(up, MIN_DOUBLE_UP_MS)
            self.assertLess(first + up, SHORT_DOUBLE_WINDOW_MS)
            self.assertGreater(second, 0)

    def test_a_double_click_fits_a_hosts_shorter_window(self):
        for seed in range(DOUBLE_DRAWS):
            model = started(heuristic(seed, double_click_ms=SHORT_DOUBLE_WINDOW_MS))
            model.click(*BUTTON, clicks=2)
            events = [event for event in model.next()[0] if event[1] in ("down", "up")]
            self.assertLess(events[1][0] + events[2][0], SHORT_DOUBLE_WINDOW_MS)

    def test_a_trained_reach_never_pauses_longer_than_training_cut_reaches(self):
        models = far_models("plan", [3])
        for seed in range(REACH_DRAWS):
            events, _ = started(human.from_export({"models": models}, seed)).move(*BUTTON)
            self.assertLessEqual(max(event[0] for event in events), PLAN_PAUSE_MS + STEP_SLACK_MS)

    def test_a_stroke_that_turns_back_never_strays_far_from_its_reach(self):
        models = far_models("pointer", [0], BACKWARD_SHARE)
        reach = math.hypot(BUTTON[0] - START[0], BUTTON[1] - START[1])
        for seed in range(REACH_DRAWS):
            model = started(human.from_export({"models": models}, seed))
            events, _ = finished(model, model.move(*BUTTON))
            farthest = max(math.hypot(move[4] - BUTTON[0], move[5] - BUTTON[1]) for move in moves(events))
            self.assertLessEqual(farthest, reach * MAX_STRAY)

    def test_a_trained_path_stops_at_the_edge_of_the_screen_as_a_host_does(self):
        models = far_models("pointer", [0], BACKWARD_SHARE)
        for seed in range(REACH_DRAWS):
            model = started(human.from_export({"models": models}, seed))
            events, _ = finished(model, model.drag(*BUTTON, *DROP_AT, *DROP_AREA))
            for move in moves(events):
                self.assertTrue(0 <= move[4] < SCREEN[0] and 0 <= move[5] < SCREEN[1], move)

    def test_a_stroke_that_lags_behind_never_jumps_onto_its_end(self):
        models = far_models("pointer", [0], LAGGING_SHARE)
        length = math.hypot(MOVED[0] - START[0], MOVED[1] - START[1])
        for seed in range(REACH_DRAWS):
            points = human.from_export({"models": models}, seed).stroke(*START, *MOVED[:2], STROKE_MS)
            last = math.hypot(points[-1][1] - points[-2][1], points[-1][2] - points[-2][2])
            self.assertLessEqual(last, length * MAX_LAST_SHARE)

    def test_a_right_click_presses_the_right_button(self):
        model = started(heuristic())
        model.click(*BUTTON, button=2)
        self.assertEqual({event[2] for event in model.next()[0] if event[1] in ("down", "up")}, {2})


class OtherPointerTest(unittest.TestCase):
    def test_a_move_reaches_without_pressing(self):
        model = started(heuristic())
        events, then = model.move(*BUTTON)
        self.assertEqual(then, "glance")
        self.assertTrue(inside(last_point(events), BUTTON))
        self.assertEqual(model.next(), ([], "done"))

    def test_a_drag_carries_with_the_button_down_and_drops_where_asked(self):
        for name, model in backends().items():
            with self.subTest(name):
                started(model).drag(*BUTTON, *DROP_AT, *DROP_AREA)
                events, then = model.next()
                self.assertEqual((then, kinds(events)), ("glance", ["down"]))
                self.assertTrue(inside(last_point(events), (*DROP_AT, *DROP_AREA)))
                model.observe(pointer=last_point(events))
                events, then = model.next()
                self.assertEqual((then, kinds(events)), ("done", ["up", "wait"]))

    def test_a_drag_grips_near_the_top_of_its_target(self):
        model = started(heuristic())
        events, _ = model.drag(*BUTTON, *DROP_AT, 0, 0)
        self.assertLess(last_point(events)[1], BUTTON[1])

    def test_a_drop_with_no_area_still_lands_near_its_point(self):
        model = started(heuristic())
        model.drag(*BUTTON, *DROP_AT, 0, 0)
        events, _ = model.next()
        self.assertTrue(inside(last_point(events), (*DROP_AT, 0, 0), DROP_PX))

    def test_a_hold_lasts_about_as_long_as_asked(self):
        model = started(heuristic())
        model.hold(*BUTTON, HOLD_MS)
        events, then = model.next()
        self.assertEqual((then, kinds(events)), ("done", ["down", "up"]))
        down = next(index for index, event in enumerate(events) if event[1] == "down")
        held = sum(event[0] for event in events[down + 1 :])
        self.assertLess(abs(held - HOLD_MS), HOLD_MS * HOLD_SLACK)

    def test_a_trained_hold_never_outlasts_its_cue_by_more_than_was_recorded(self):
        models = far_models("holds", [0])
        for seed in range(REACH_DRAWS):
            model = started(human.from_export({"models": models}, seed))
            events, _ = finished(model, model.hold(*BUTTON, HOLD_MS))
            down = next(index for index, event in enumerate(events) if event[1] == "down")
            up = next(index for index, event in enumerate(events) if event[1] == "up")
            self.assertLessEqual(sum(event[0] for event in events[down + 1 : up + 1]), HOLD_MS * MAX_HOLD_SHARE)

    def test_a_cued_release_comes_as_late_as_the_users_did(self):
        model = heuristic()
        for key, recorded in ((False, RECORDED_CUE_MOUSE_MS), (True, RECORDED_CUE_KEY_MS)):
            with self.subTest(key=key):
                draws = [model.cue_reaction(key) for _ in range(CUE_DRAWS)]
                self.assertGreaterEqual(min(draws), MIN_CUE_REACTION_MS)
                self.assertAlmostEqual(statistics.median(draws), recorded, delta=recorded * CUE_ERROR)

    def test_a_long_hold_wavers_near_its_press_as_the_users_held_presses_did(self):
        for name, model in backends().items():
            for seed in range(WAVER_DRAWS):
                with self.subTest(name, seed=seed):
                    model = started({"heuristic": heuristic, "trained": trained_mover}[name](seed))
                    events, _ = finished(model, model.hold(*BUTTON, LONG_HOLD_MS))
                    down = next(index for index, event in enumerate(events) if event[1] == "down")
                    up = next(index for index, event in enumerate(events) if event[1] == "up")
                    pressed = last_point(events[:down])
                    points = [(move[4], move[5]) for move in moves(events[down:up])]
                    self.assertTrue(points)
                    self.assertLessEqual(max(math.dist(point, pressed) for point in points), MAX_HOLD_STRAY_PX)

    def test_a_held_press_keeps_to_the_leash_it_is_given(self):
        model = started(heuristic())
        model.configure(leash=LEASH_PX)
        events, _ = finished(model, model.hold(*BUTTON, LONG_HOLD_MS))
        down = next(index for index, event in enumerate(events) if event[1] == "down")
        pressed = last_point(events[:down])
        points = [(move[4], move[5]) for move in moves(events[down:])]
        self.assertLessEqual(max((math.dist(point, pressed) for point in points), default=0), LEASH_PX + 1)

    def test_a_button_the_caller_holds_down_wavers_for_as_long_as_asked(self):
        model = started(heuristic())
        model.click(*BUTTON)
        model.next()
        events, then = model.held(LONG_HOLD_MS)
        self.assertEqual(then, "done")
        self.assertTrue(moves(events))
        self.assertEqual(set(kinds(events)) - {"wait"}, set())
        self.assertAlmostEqual(sum(event[0] for event in events), LONG_HOLD_MS, delta=1.0)

    def test_a_trained_drag_never_waits_longer_than_a_recorded_drag(self):
        models = far_models("drags", [0, 2])
        for seed in range(REACH_DRAWS):
            model = started(human.from_export({"models": models}, seed))
            events, _ = finished(model, model.drag(*BUTTON, *DROP_AT, *DROP_AREA))
            self.assertLessEqual(max(event[0] for event in events), MAX_DRAG_WAIT_MS + STEP_SLACK_MS)


class KeysAndWheelTest(unittest.TestCase):
    def test_a_scroll_nets_its_notches_and_its_drift_moves_the_pointer(self):
        model = started(heuristic())
        events, then = model.wheel(NOTCHES)
        self.assertEqual(then, "done")
        self.assertEqual(sum(event[2] for event in events if event[1] == "wheel"), NOTCHES)
        if moves(events):
            self.assertEqual(last_point(events), tuple(model.position()))

    def test_a_hand_outside_the_pane_moves_into_it_before_scrolling(self):
        model = started(heuristic())
        events, _ = model.wheel(NOTCHES, pane=BUTTON)
        first_wheel = next(index for index, event in enumerate(events) if event[1] == "wheel")
        self.assertTrue(inside(last_point(events[:first_wheel]), BUTTON))
        self.assertTrue(inside(tuple(model.position()), BUTTON))
        self.assertEqual(moves(model.wheel(NOTCHES, pane=BUTTON)[0][:1]), [])

    def test_trained_notches_wait_no_longer_than_a_burst_was_recorded(self):
        model = human.from_export({"models": far_models("scroll", [0])}, SEED)
        for _ in range(SCROLL_DRAWS):
            events, _ = model.wheel(NOTCHES)
            self.assertLessEqual(max(event[0] for event in events if event[1] == "wheel"), BURST_GAP_MS)

    def test_typing_ends_with_exactly_the_text(self):
        for name, model in backends().items():
            with self.subTest(name):
                events, then = model.type(TEXT)
                self.assertEqual(then, "done")
                self.assertEqual(apply_keys(timed(events)), TEXT)

    def test_typing_without_mistakes_never_backspaces(self):
        model = heuristic(typo_rate=0.5)
        events, _ = model.type(TEXT, mistakes=False)
        self.assertNotIn("Backspace", {event[2] for event in events if event[1] == "key_down"})
        events, _ = model.type(TEXT)
        self.assertIn("Backspace", {event[2] for event in events if event[1] == "key_down"})

    def test_a_chord_holds_its_modifiers_around_the_key(self):
        events, then = heuristic().chord(["Control", "Shift", "t"])
        self.assertEqual(then, "done")
        self.assertEqual(
            [event[1:] for event in events if event[1] != "wait"],
            [
                ("key_down", "Control"),
                ("key_down", "Shift"),
                ("key_down", "t"),
                ("key_up", "t"),
                ("key_up", "Shift"),
                ("key_up", "Control"),
            ],
        )
        self.assertTrue(all(event[0] > 0 for event in events[1:]))

    def test_a_chord_is_timed_as_the_user_pressed_shortcuts(self):
        model, leads, lags = heuristic(), [], []
        for _ in range(CHORD_DRAWS):
            events, _ = model.chord(["Control", "l"])
            self.assertEqual([event[1:] for event in events][2:], [("key_up", "l"), ("key_up", "Control")])
            leads.append(events[1][0])
            lags.append(events[3][0])
        for drawn, recorded in ((leads, RECORDED_CHORD_LEAD_MS), (lags, RECORDED_CHORD_LAG_MS)):
            self.assertLess(abs(statistics.median(drawn) / recorded - 1), CHORD_ERROR)

    def test_a_trained_chord_stays_within_what_was_recorded(self):
        rng = random.Random(1)
        models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan", "chords")}
        model = human.from_export({"models": models}, SEED)
        for _ in range(CHORD_DRAWS):
            events, _ = model.chord(["Control", "Shift", "t"])
            self.assertLessEqual(max(event[0] for event in events), MAX_CHORD_MS)

    def test_a_held_key_lasts_about_as_long_as_asked(self):
        events, _ = heuristic().hold_key("space", HOLD_MS)
        self.assertEqual([event[1:] for event in events], [("key_down", "space"), ("key_up", "space")])
        self.assertLess(abs(events[1][0] - HOLD_MS), HOLD_MS * HOLD_SLACK)


class ModifierTest(unittest.TestCase):
    def test_a_modified_click_holds_its_keys_around_the_press(self):
        for name, model in backends().items():
            with self.subTest(name):
                events, then = finished(model, started(model).click(*BUTTON, keys=["Control"]))
                self.assertEqual(then, "done")
                self.assertEqual(
                    [event[1:3] for event in events if event[1] not in ("move", "wait")],
                    [("key_down", "Control"), ("down", 0), ("up", 0), ("key_up", "Control")],
                )

    def test_a_modified_drag_holds_its_key_from_before_the_grip_to_after_the_drop(self):
        model = started(heuristic())
        events, _ = finished(model, model.drag(*BUTTON, *DROP_AT, *DROP_AREA, keys=["Meta"]))
        actions = [event[1] for event in events if event[1] not in ("move", "wait")]
        self.assertEqual(actions, ["key_down", "down", "up", "key_up"])

    def test_several_modifiers_go_down_in_order_and_come_up_in_reverse(self):
        model = started(heuristic())
        events, _ = finished(model, model.click(*BUTTON, keys=["Control", "Shift"]))
        keys = [event[1:3] for event in events if event[1] in ("key_down", "key_up")]
        expected = [("key_down", "Control"), ("key_down", "Shift"), ("key_up", "Shift"), ("key_up", "Control")]
        self.assertEqual(keys, expected)

    def test_modifiers_are_timed_as_the_user_held_them(self):
        def times(model):
            events, _ = finished(model, started(model).click(*BUTTON, keys=["Control"]))
            at, moments = 0.0, {}
            for event in events:
                at += event[0]
                moments[event[1]] = at
            return moments["down"] - moments["key_down"], moments["key_up"] - moments["up"]

        leads, lags = zip(*(times(heuristic(seed)) for seed in range(MODIFIER_DRAWS)), strict=True)
        for drawn, recorded in ((leads, RECORDED_MODIFIER_LEAD_MS), (lags, RECORDED_MODIFIER_LAG_MS)):
            self.assertGreater(min(drawn), 0)
            self.assertLess(abs(statistics.median(drawn) / recorded - 1), MODIFIER_ERROR)

    def test_a_trained_modifier_stays_within_what_was_recorded(self):
        rng = random.Random(1)
        models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan", "modifier_clicks")}
        bias = models["modifier_clicks"]["head.bias"]
        for mixture in range(MIXTURES):
            bias[mixture * (1 + 2 * 2) + 1] = FAR_LOG_MS
        for seed in range(MODIFIER_DRAWS // 10):
            model = started(human.from_export({"models": models}, seed))
            events, _ = finished(model, model.click(*BUTTON, keys=["Control"]))
            self.assertLessEqual(max(event[0] for event in events if event[1] != "wait"), MAX_MODIFIER_MS)

    def test_a_given_up_intent_lets_its_keys_go(self):
        model = started(heuristic())
        model.click(*BUTTON, keys=["Control", "Shift"])
        model.observe(target=None)
        events, then = model.next()
        self.assertEqual(then, "lost")
        self.assertEqual(
            [event[1:3] for event in events if event[1] != "wait"], [("key_up", "Shift"), ("key_up", "Control")]
        )


class EntryTest(unittest.TestCase):
    def test_a_pointer_never_placed_first_appears_just_inside_an_edge(self):
        width, height = SCREEN
        entries = set()
        for seed in range(ENTRY_DRAWS):
            model = heuristic(seed)
            x, y = moves(model.move(*BUTTON)[0])[0][4:6]
            near = min(x, width - x, height - y)
            self.assertLessEqual(near, EDGE_SLACK_PX, (x, y))
            entries.add((round(x), round(y)))
        self.assertGreater(len(entries), ENTRY_DRAWS // 2)

    def test_a_trained_pointer_first_appears_where_the_users_hand_rested(self):
        rng = random.Random(1)
        models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan")}
        model = human.from_export({"models": models, "entries": [list(RESTING_SHARE)]}, SEED)
        x, y = moves(model.move(*BUTTON)[0])[0][4:6]
        self.assertLess(math.dist((x, y), (SCREEN[0] * RESTING_SHARE[0], SCREEN[1] * RESTING_SHARE[1])), EDGE_SLACK_PX)

    def test_a_resting_spot_off_the_screen_still_starts_on_it(self):
        rng = random.Random(1)
        models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan")}
        model = human.from_export({"models": models, "entries": [[1.9, -0.2]]}, SEED)
        x, y = moves(model.move(*BUTTON)[0])[0][4:6]
        self.assertTrue(0 <= x < SCREEN[0] and 0 <= y < SCREEN[1], (x, y))

    def test_a_placed_pointer_starts_where_it_was_put(self):
        model = started(heuristic())
        x, y = moves(model.move(*BUTTON)[0])[0][4:6]
        self.assertLess(math.dist((x, y), START), EDGE_SLACK_PX)


class AccentTest(unittest.TestCase):
    def test_a_character_with_no_key_comes_after_a_hesitation(self):
        def last_gap(text, seed):
            events, _ = heuristic(seed).type(text, mistakes=False)
            return next(event[0] for event in reversed(events) if event[1] == "key_down")

        plain = statistics.median(last_gap("cafe", seed) for seed in range(ACCENT_DRAWS))
        accented = statistics.median(last_gap("caf\u00e9", seed) for seed in range(ACCENT_DRAWS))
        self.assertGreater(accented, plain * HESITATION_RATIO)

    def test_accents_are_typed_as_the_host_composes_them(self):
        expected = {
            "dead": ["c", "a", "f", "'", "e", "Shift", '"', "u"],
            "compose": ["c", "a", "f", "Compose", "'", "e", "Compose", "Shift", '"', "u"],
            "option": ["c", "a", "f", "Alt", "e", "e", "Alt", "u", "u"],
        }
        for accents, keys in expected.items():
            with self.subTest(accents):
                events, _ = heuristic(accents=accents).type("caf\u00e9\u00fc", mistakes=False)
                self.assertEqual(key_downs(events), keys)

    def test_a_capital_accent_shifts_its_letter(self):
        events, _ = heuristic(accents="dead").type("\u00c9", mistakes=False)
        self.assertEqual(key_downs(events), ["'", "Shift", "E"])

    def test_with_no_way_to_compose_a_character_goes_as_one_key(self):
        for accents in (None, "dead"):
            with self.subTest(accents):
                settings = {} if accents is None else {"accents": accents}
                events, _ = heuristic(**settings).type("ok \U0001f600", mistakes=False)
                self.assertEqual(key_downs(events), ["o", "k", " ", "\U0001f600"])


class IdleTest(unittest.TestCase):
    def test_a_rest_nudges_for_exactly_as_long_as_asked(self):
        model = started(heuristic())
        events, then = model.rest(REST_MS)
        self.assertEqual(then, "done")
        self.assertAlmostEqual(sum(event[0] for event in events), REST_MS)
        self.assertEqual(kinds(events)[-1:], ["wait"])
        self.assertEqual(last_point(events) if moves(events) else START, tuple(model.position()))

    def test_reading_moves_over_the_passage_for_as_long_as_reading_takes(self):
        model = started(heuristic())
        model.set_position(*READ_FROM)
        events, then = model.read_words(*PASSAGE, READ_LINES, READ_WORDS)
        self.assertEqual(then, "done")
        self.assertGreater(sum(event[0] for event in events), 0)
        left, _, width, _ = PASSAGE
        for move in moves(events):
            self.assertLessEqual(left - width * READ_MARGIN, move[4], move)
            self.assertLessEqual(move[4], left + width * (1 + READ_MARGIN))


class RestRulesTest(unittest.TestCase):
    def test_a_hand_left_on_the_keys_does_not_fidget(self):
        model = started(heuristic())
        model.type(TEXT)
        self.assertEqual(moves(model.rest(LONG_REST_MS)[0]), [])
        self.assertEqual(moves(model.rest(LONG_REST_MS, since_key_ms=10, since_mouse_ms=5000)[0]), [])
        self.assertTrue(moves(model.rest(LONG_REST_MS, since_key_ms=5000, since_mouse_ms=10)[0]))

    def test_a_hand_nudges_no_longer_after_mouse_input_than_any_recorded_rest(self):
        model = started(heuristic())
        model.click(*BUTTON)
        model.next()
        events, _ = model.rest(LONG_REST_MS)
        at, last = 0.0, 0.0
        for event in events:
            at += event[0]
            if event[1] == "move":
                last = at
        self.assertLessEqual(last, LONGEST_RECORDED_REST_MS)
        self.assertEqual(moves(model.rest(LONG_REST_MS)[0]), [])
        self.assertEqual(moves(model.rest(LONG_REST_MS, since_key_ms=FOREVER_MS, since_mouse_ms=30000)[0]), [])
        self.assertTrue(moves(model.rest(LONG_REST_MS, since_key_ms=FOREVER_MS, since_mouse_ms=0)[0]))

    def test_a_resting_hand_keeps_to_the_leash_it_is_given(self):
        for name, model in backends().items():
            with self.subTest(name):
                started(model).configure(leash=LEASH_PX)
                model.click(*BUTTON)
                model.next()
                rest = tuple(model.position())
                points = [(move[4], move[5]) for move in moves(model.rest(LONG_REST_MS)[0])]
                self.assertTrue(points)
                self.assertLessEqual(max(math.dist(point, rest) for point in points), LEASH_PX + 1)


class PauseTest(unittest.TestCase):
    def test_an_intent_waits_only_what_is_left_of_the_users_pause(self):
        firsts = {}
        for idle in (0, FOREVER_MS, None):
            model = started(heuristic())
            model.click(*BUTTON)
            model.next()
            timing = {} if idle is None else {"idle_ms": idle}
            firsts[idle] = model.type(TEXT, **timing)[0][0][0]
        self.assertGreater(firsts[0], 0)
        self.assertEqual((firsts[FOREVER_MS], firsts[None]), (0, 0))

    def test_a_new_step_pauses_even_between_keys_on_both_backends(self):
        for name, model in (("heuristic", heuristic()), ("trained", trained_pauser(SEED))):
            with self.subTest(name):
                model.type(TEXT)
                self.assertEqual(model.type(TEXT, idle_ms=0)[0][0][0], 0)
                self.assertGreater(model.type(TEXT, idle_ms=0, new_step=True)[0][0][0], 0)

    def test_a_new_step_pauses_longer_than_the_same_kind_again(self):
        def first(new_step):
            waits = []
            for seed in range(PAUSE_DRAWS):
                model = started(trained_pauser(seed))
                model.type(TEXT)
                waits.append(model.click(*MOVED, idle_ms=0, new_step=new_step)[0][0][0])
            return statistics.median(waits)

        self.assertNotEqual(first(True), first(False))


class FindTest(unittest.TestCase):
    def test_a_lost_pointer_is_found_by_nudging_it_at_once_until_it_is_seen(self):
        for name, model in backends().items():
            with self.subTest(name):
                events, then = started(model).find_pointer()
                self.assertEqual(then, "glance")
                self.assertTrue(moves(events))
                self.assertLess(sum(event[0] for event in events), MAX_FIND_NUDGE_MS)
                model.observe(pointer=SEEN)
                self.assertEqual(model.next(), ([], "done"))
                self.assertEqual(tuple(model.position()), SEEN)

    def test_a_pointer_at_an_edge_or_corner_is_searched_for_inward(self):
        width, height = SCREEN
        for start in [(x, y) for x in (0, width / 2, width - 1) for y in (0, height / 2, height - 1)]:
            if start == (width / 2, height / 2):
                continue
            with self.subTest(start):
                model = heuristic()
                model.set_position(*start)
                end = last_point(model.find_pointer()[0])
                for axis, size in enumerate(SCREEN):
                    if start[axis] in (0, size - 1):
                        self.assertGreaterEqual(abs(end[axis] - start[axis]), INWARD_PX)
                        self.assertLess(abs(end[axis] - size / 2), abs(start[axis] - size / 2))

    def test_a_search_starts_toward_the_middle_wherever_the_pointer_is_thought_to_be(self):
        # the tracked position may be wrong, as when a reach ran into an edge the curve did not expect
        middle = (SCREEN[0] / 2, SCREEN[1] / 2)
        for start in ((1500.0, 700.0), (300.0, 1200.0), (2000.0, 100.0)):
            with self.subTest(start):
                model = heuristic()
                model.set_position(*start)
                end = last_point(model.find_pointer()[0])
                for axis in (0, 1):
                    toward = math.copysign(1, middle[axis] - start[axis])
                    self.assertGreaterEqual((end[axis] - start[axis]) * toward, INWARD_PX)

    def test_a_pointer_never_seen_is_given_up(self):
        model = started(heuristic())
        events, then, nudges = *model.find_pointer(), 1
        while then == "glance":
            events, then = model.next()
            nudges += then == "glance"
        self.assertEqual((then, events), ("lost", []))
        self.assertGreater(nudges, 1)


class TakeoverTest(unittest.TestCase):
    def test_a_person_taking_over_ends_the_intent_where_the_pointer_was_left(self):
        model = started(heuristic())
        events, _ = model.click(*BUTTON)
        model.observe(taken_over=CUT_AT)
        self.assertEqual(tuple(model.position()), last_point(events[:CUT_AT]))
        with self.assertRaises(ValueError):
            model.next()

    def test_taking_over_during_the_last_chunk_still_counts(self):
        model = started(heuristic())
        model.wheel(NOTCHES)
        model.observe(taken_over=0)
        self.assertEqual(tuple(model.position()), START)

    def test_a_takeover_lets_go_of_whatever_it_left_held(self):
        model = started(heuristic())
        model.drag(*BUTTON, *DROP_AT, *DROP_AREA, keys=["Meta"])
        events, _ = model.next()
        model.observe(taken_over=[event[1] for event in events].index("down") + 1)
        events, then = model.next()
        self.assertEqual(then, "done")
        self.assertEqual([event[1:3] for event in events], [("up", 0), ("key_up", "Meta")])

    def test_a_new_intent_first_lets_go_of_what_the_last_one_held(self):
        model = started(heuristic())
        model.click(*BUTTON, keys=["Control"])
        events, _ = model.type(TEXT)
        self.assertEqual(events[0][1:], ("key_up", "Control"))

    def test_a_look_outside_an_intent_is_an_error(self):
        with self.assertRaises(ValueError):
            heuristic().observe(pointer=START)


if __name__ == "__main__":
    unittest.main()
