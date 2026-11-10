"""end-to-end tests of the heuristic backend, which needs no model file, through the shared api.

the numbers come from the baseline model in BASELINES.md, which this backend has to match. every primitive
must work the same with a trained model behind it, so the caller only changes what it loads.
"""

import math
import random
import statistics
import unittest
from itertools import pairwise

import human
from tests.test_core import MIXTURES, SHAPES, random_weights
from tests.test_e2e import apply_keys

SEED = 7
FAR = (1800.0, 900.0)
LIFT_MS = 60
RESET_MS = 150
MAX_REPORT = 127
DRIFT_CAP = 120
FIDGET_REACH = 30
HEURISTIC_LEASH_PX = 10
# a passage on screen as (left, top, width, height), read from a point on its first line
PASSAGE = (400.0, 300.0, 1100.0, 140.0)
READ_FROM = (420.0, 310.0)
READ_LINES, READ_MS, READ_STEP_MS = 4, 6000.0, 50.0
READ_MARGIN = 0.25
# the recorded hand nudged once per 9.8 s of idle time, and nudges this close felt constant
RECORDED_FIDGET_GAP_MS = 9800
MIN_FIDGET_GAP_MS = 2000
# the longest wait before a nudge, and the longest a nudge itself takes, part of its first report
MAX_FIDGET_GAP_MS, MAX_NUDGE_MS = 28000, 1000
SMALL_DESKTOP_GAIN = 0.25
SHIFT, CONTROL = 0x02, 0x01
USAGE_A, BACKSPACE = 0x04, 0x2A
PLAIN_USAGES = {**{digit: 0x1E + index for index, digit in enumerate("1234567890")}, " ": 0x2C, ",": 0x36, ".": 0x37}
MAX_KEY_HOLD_MS = 300
# android takes a press held 400 ms for a long press, the recorded leaves were cut at 5 s, and a
# double click is two presses within 500 ms. FAR_LOG_MS is a minute as the networks scale it
MAX_CLICK_HOLD_MS, MAX_LEAVE_MS, MAX_DOUBLE_GAP_MS = 400, 5000, 500
FAR_LOG_MS = 1.4
# a calculator button. the user aimed again after stopping inside a target this often, by how far
# off its middle the stop was as a share of half its size, always after stopping outside, and at
# most 10 times a reach in 99 of 100. their fixes of 16 px or less were single strokes, which
# have no still over 30 ms by definition, taking 50 to 150 ms
AIM, BUTTON, TINY = (900.0, 500.0), (60.0, 44.0), (4.0, 4.0)
REAIM_SHARES, REAIM_CHANCES = (0.125, 0.375, 0.625, 0.875), (0.20, 0.36, 0.57, 0.79)
REAIM_TRIALS, REAIM_DELTA = 400, 0.07
MAX_CORRECTIONS = 10
FIX_PX, FIX_MS, STROKE_GAP_MS = 16.0, (50, 150), 30
SMALL_HOST_GAIN = 0.2
# the user's last motion to press, p10, p50, and p90
RECORDED_SETTLE_MS, SETTLE_DRAWS, SETTLE_ERROR = (28, 104, 296), 4000, 0.15
SCREEN = (2560, 1440)
LOOKS = 4
PRACTICE = 40
LATE = 10
FIRST_MISS_PX = 50
LANDED_PX = 4
# a steady pace sits where reaches rarely go, so the curve knows it less well
DIRECT_PX = 10
WIDE = 100000
# a device's sleep before each report runs up to this long, and it sends one at most this often
SLACK_MS = 1.0
REPORT_MS = 8.0
REACH_SPEEDS = (0.8, 3.2)
CURVE_ERROR = 0.06
# a small screen with targets near its top and bottom
SMALL = (640, 360)
EDGE_TARGETS = (320, 340, 60, 80, 330, 345, 50, 70)
EDGE_CURVE_ERROR = 0.1


def heuristic(seed=SEED, **settings):
    model = human.load("heuristic", seed)
    model.configure(**settings)
    return model


def moved(reports):
    return sum(r[1] for r in reports), sum(r[2] for r in reports)


class BackendTest(unittest.TestCase):
    def test_every_primitive_answers_with_no_model_file(self):
        model = heuristic()
        model.set_position(10, 10)
        self.assertTrue(model.reach(0, 0, 900, 400, 80, 30))
        self.assertTrue(model.stroke(0, 0, 300, 100, 200))
        self.assertEqual(len(model.press_offset(80, 30)), 2)
        self.assertEqual(len(model.click_times(80, 30)), 2)
        self.assertGreater(model.settle(), 0)
        self.assertGreater(model.double_gap(80), 0)
        self.assertEqual(len(model.drag_times(400, 80, 30)), 3)
        self.assertGreater(model.hold_time(6000), 0)
        self.assertGreaterEqual(model.pause("mouse", "key"), 0)
        self.assertEqual(len(model.scroll(12)), 12)
        self.assertTrue(model.typing("hello"))
        self.assertEqual(len(model.click_drift()), 2)
        self.assertTrue(model.scroll_steps(6))
        self.assertTrue(model.move_to(500, 500, 40, 20))
        self.assertAlmostEqual(model.read_time(238), 60000, delta=60000 * 0.3)

    def test_a_seed_repeats_and_another_differs(self):
        first = heuristic(3).move_to(900, 400, 40, 20)
        self.assertEqual(first, heuristic(3).move_to(900, 400, 40, 20))
        self.assertNotEqual(first, heuristic(4).move_to(900, 400, 40, 20))

    def test_a_trained_model_falls_back_for_what_it_lacks(self):
        rng = random.Random(1)
        models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan")}
        model = human.from_export({"models": models}, SEED)
        self.assertEqual(MIXTURES, 5)
        self.assertEqual(len(model.click_times(80, 30)), 2)
        self.assertEqual(len(model.scroll(5)), 5)
        self.assertEqual(apply_keys(model.typing("plain words")), "plain words")

    def test_both_backends_share_reports_in_counts(self):
        rng = random.Random(1)
        models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan")}
        for model in (human.from_export({"models": models}, SEED), heuristic()):
            model.configure(gain=0.5)
            model.set_position(100, 100)
            reports = model.move_to(700, 500, 40, 20)
            self.assertEqual(moved(reports), (1200, 800))
            self.assertEqual(model.position(), [700.0, 500.0])


class MotionTest(unittest.TestCase):
    def test_a_reach_ends_on_target_for_any_gain(self):
        for gain in (0.38, 0.84, 0.98, 2.0):
            model = heuristic(gain=gain)
            model.set_position(100, 100)
            model.move_to(*FAR, 40, 20)
            x, y = model.position()
            self.assertLessEqual(abs(x - FAR[0]), gain / 2 + 1e-9)
            self.assertLessEqual(abs(y - FAR[1]), gain / 2 + 1e-9)

    def test_reports_stay_within_what_a_mouse_can_send(self):
        model = heuristic(correction=0, desk_width=0)
        model.set_position(100, 100)
        reports = model.move_to(*FAR, 40, 20)
        self.assertLessEqual(max(max(abs(r[1]), abs(r[2])) for r in reports), MAX_REPORT)
        self.assertAlmostEqual(statistics.median(r[0] for r in reports), 1.0, delta=0.5)

    def test_a_stroke_takes_about_what_fitts_law_says(self):
        spent = []
        for seed in range(30):
            model = heuristic(seed, correction=0, desk_width=0)
            model.set_position(0, 0)
            spent.append(sum(r[0] for r in model.move_to(1000, 0, 40, 20)))
        self.assertGreater(statistics.median(spent), 200)
        self.assertLess(statistics.median(spent), 900)

    def test_the_desk_remembers_where_the_hand_is(self):
        model = heuristic(correction=0)
        model.set_position(0, 0)
        lifts = 0
        for _ in range(6):
            model.set_position(0, 0)
            lifts += sum(r[0] > LIFT_MS for r in model.move_to(1500, 0, 40, 20))
        self.assertGreater(lifts, 0)

    def test_no_desk_means_no_lifts(self):
        model = heuristic(correction=0, desk_width=0, desk_height=0)
        model.set_position(0, 0)
        self.assertFalse(any(r[0] > LIFT_MS for r in model.move_to(2400, 0, 40, 20)))

    def test_a_drag_never_lifts_or_misses(self):
        for seed in range(10):
            model = heuristic(seed, correction=1.0)
            model.set_position(0, 0)
            reports = model.move_to(2400, 100, 40, 20, carrying=True)
            self.assertFalse(any(r[0] > LIFT_MS for r in reports))
            self.assertEqual(moved(reports), (2400, 100))

    def test_a_reported_position_replans_from_there(self):
        model = heuristic(gain=1.0)
        model.set_position(100, 100)
        model.move_to(900, 500, 40, 20)
        model.set_position(880, 510)
        self.assertEqual(moved(model.move_to(900, 500, 40, 20)), (20, -10))

    def test_a_look_that_finds_a_miss_corrects_it_and_a_landing_needs_nothing(self):
        for model in (heuristic(gain=1.0), human.load("heuristic", SEED + 1)):
            self.assertEqual(model.correct(900, 500, 900, 500, 40, 20), [])
            self.assertEqual(model.correct(901, 500, 900, 500, 40, 20), [])
            fix = model.correct(880, 510, 900, 500, 40, 20)
            self.assertEqual(moved(fix), (20, -10))
            self.assertGreaterEqual(fix[0][0], 40, "someone has to notice first")

    def test_a_sighting_teaches_the_gain_of_a_host(self):
        model = heuristic(gain=1.0, correction=0, desk_width=0)
        model.set_position(0, 500)
        model.move_to(1000, 500, 40, 20)
        fix = model.correct(800, 500, 1000, 500, 40, 20)
        self.assertAlmostEqual(moved(fix)[0], 250, delta=3)

    def test_a_pointer_stopped_by_an_edge_teaches_nothing(self):
        model = heuristic(gain=1.0, correction=0, desk_width=0)
        model.set_position(500, 500)
        model.move_to(0, 500, 40, 20)
        model.see(0, 500)
        self.assertEqual(set(gains(model)), {1.0})

    def test_a_small_move_teaches_nothing_because_a_few_pixels_of_error_would_dominate(self):
        model = heuristic(gain=1.0, correction=0, desk_width=0)
        model.set_position(0, 0)
        model.move_to(10, 0, 40, 20)
        self.assertEqual(moved(model.correct(8, 0, 30, 0, 40, 20))[0], 22)

    def test_an_impossible_sighting_teaches_nothing(self):
        model = heuristic(gain=1.0, correction=0, desk_width=0)
        model.set_position(0, 0)
        model.move_to(100, 0, 40, 20)
        self.assertEqual(moved(model.correct(2100, 0, 2000, 0, 40, 20))[0], -100)

    def test_a_host_sets_how_long_clicks_and_keys_are_held(self):
        model = heuristic(click_hold_min=200, click_hold_max=210, key_hold_min=150, key_hold_max=160, variance=0)
        for _ in range(20):
            self.assertTrue(200 <= model.click_times(80, 30)[0] <= 210)
        events = model.typing("holding keys")
        downs = {}
        for at, action, key in events:
            if action == "down":
                downs[key] = at
            elif key != "Shift":
                self.assertTrue(150 <= at - downs[key] <= 160, (key, at - downs[key]))

    def test_trained_click_times_stay_within_what_was_recorded(self):
        def clicker(stretched):
            rng = random.Random(1)
            models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan", "clicks", "doubles")}
            for name, outputs, timed in (("clicks", 4, (2, 3)), ("doubles", 3, (0, 1, 2))):
                bias = models[name]["head.bias"]
                for mixture in range(MIXTURES) if stretched else ():
                    for output in timed:
                        bias[mixture * (1 + 2 * outputs) + 1 + output] = FAR_LOG_MS
            return human.from_export({"models": models}, SEED)

        for stretched in (True, False):
            model = clicker(stretched)
            times = [model.click_times(30, 30, 0) for _ in range(200)]
            gaps = [model.double_gap(30) for _ in range(200)]
            self.assertLessEqual(max(hold for hold, _ in times), MAX_CLICK_HOLD_MS, "longer is a long press")
            self.assertLessEqual(max(leave for _, leave in times), MAX_LEAVE_MS)
            self.assertLessEqual(max(gaps), MAX_DOUBLE_GAP_MS, "longer is two clicks")

    def test_click_drift_is_rare_and_a_single_count(self):
        model = heuristic()
        model.set_position(100, 100)
        drifts = [model.click_drift() for _ in range(2000)]
        moved_ones = [d for d in drifts if d != [0, 0]]
        self.assertAlmostEqual(len(moved_ones) / len(drifts), 0.13, delta=0.03)
        self.assertTrue(all(abs(d[0]) + abs(d[1]) == 1 for d in moved_ones))

    def test_a_resting_hand_nudges_about_as_often_as_the_recorded_one(self):
        model = heuristic()
        model.set_position(500, 500)
        waits = [model.fidget()[0][0] for _ in range(400)]
        self.assertGreaterEqual(min(waits), MIN_FIDGET_GAP_MS)
        self.assertAlmostEqual(statistics.mean(waits), RECORDED_FIDGET_GAP_MS, delta=RECORDED_FIDGET_GAP_MS * 0.2)

    def test_a_fidget_stays_on_its_leash(self):
        model = heuristic()
        model.set_position(500, 500)
        for _ in range(100):
            self.assertTrue(model.fidget())
            x, y = model.position()
            self.assertLess(max(abs(x - 500), abs(y - 500)), FIDGET_REACH)

    def test_a_trained_fidget_repeats_by_seed_and_stays_on_its_leash(self):
        def fidgeter(seed):
            rng = random.Random(1)
            names = ("pointer", "plan", "fidgets")
            model = human.from_export({"models": {name: random_weights(rng, *SHAPES[name]) for name in names}}, seed)
            model.configure(gain=1.0)
            model.set_position(500, 500)
            return model

        def nudges(model, count):
            return [model.fidget() for _ in range(count)]

        model = fidgeter(SEED)
        made = nudges(model, 100)
        self.assertEqual(made[:5], nudges(fidgeter(SEED), 5))
        self.assertNotEqual(made[:5], nudges(fidgeter(SEED + 1), 5))
        plain = heuristic(SEED, gain=1.0)
        plain.set_position(500, 500)
        self.assertNotEqual(made[:5], nudges(plain, 5), "the network makes the nudge")
        self.assertTrue(all(made))
        x, y = model.position()
        self.assertLess(max(abs(x - 500), abs(y - 500)), FIDGET_REACH)
        reaches = [math.hypot(sum(r[1] for r in nudge), sum(r[2] for r in nudge)) for nudge in made]
        self.assertGreater(max(reaches), HEURISTIC_LEASH_PX + 1, "a recorded nudge is larger than the hand tuned leash")
        self.assertLess(min(nudge[0][0] for nudge in made), MIN_FIDGET_GAP_MS)
        self.assertLessEqual(max(nudge[0][0] for nudge in made), MAX_FIDGET_GAP_MS + MAX_NUDGE_MS)
        held_back = fidgeter(SEED)
        held_back.configure(trained_fidgets=0)
        self.assertGreaterEqual(min(nudge[0][0] for nudge in nudges(held_back, 100)), MIN_FIDGET_GAP_MS)

    def test_a_nudge_always_moves_even_on_a_host_showing_counts_larger_than_the_recording_did(self):
        rng = random.Random(1)
        models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan", "fidgets")}
        desktop = {
            "gain_curve": [[0.2, SMALL_DESKTOP_GAIN], [8.0, SMALL_DESKTOP_GAIN]],
            "pixels_per_count": SMALL_DESKTOP_GAIN,
        }
        model = human.from_export({"models": models, "desktop": desktop}, SEED)
        model.configure(gain=1.0)
        model.set_position(500, 500)
        self.assertTrue(all(model.fidget() for _ in range(200)))

    def test_reading_follows_the_passage_for_as_long_as_it_takes(self):
        rng = random.Random(1)
        names = ("pointer", "plan", "read_paths")
        trained = human.from_export({"models": {name: random_weights(rng, *SHAPES[name]) for name in names}}, SEED)
        for model in (trained, heuristic(SEED)):
            model.configure(gain=1.0)
            points = model.read_path(*READ_FROM, *PASSAGE, READ_LINES, READ_MS)
            self.assertAlmostEqual(sum(p[0] for p in points), READ_MS, delta=READ_STEP_MS)
            left, top, width, height = PASSAGE
            for _, x, y in points:
                self.assertTrue(left - width * READ_MARGIN <= x <= left + width * (1 + READ_MARGIN), x)
                self.assertTrue(top - height * READ_MARGIN <= y <= top + height * (1 + READ_MARGIN), y)
        self.assertGreater(len(trained.read_path(*READ_FROM, *PASSAGE, READ_LINES, READ_MS)), 10)
        self.assertEqual(heuristic(SEED).read_path(*READ_FROM, *PASSAGE, READ_LINES, READ_MS), [(READ_MS, *READ_FROM)])
        trained.set_position(*READ_FROM)
        reports = trained.read(*PASSAGE, READ_LINES, READ_MS)
        self.assertTrue(reports)
        moved = (READ_FROM[0] + sum(r[3] for r in reports), READ_FROM[1] + sum(r[4] for r in reports))
        self.assertAlmostEqual(math.dist(moved, trained.position()), 0, places=6)

    def test_a_position_can_be_given_without_moving_where_the_hand_rests(self):
        for keep_rest, home in ((True, 500), (False, 540)):
            model = heuristic(gain=1.0)
            model.set_position(500, 500)
            model.set_position(540, 500, keep_rest=keep_rest)
            for _ in range(40):
                model.fidget()
            self.assertLess(abs(model.position()[0] - home), FIDGET_REACH, keep_rest)

    def test_a_correction_after_a_look_is_slower_than_a_plain_move(self):
        fixes, moves = [], []
        for seed in range(30):
            fix = heuristic(seed, desk_width=0).correct(700, 500, 1000, 500, 40, 20)
            fixes.append(sum(r[0] for r in fix[1:]))
            model = heuristic(seed, desk_width=0)
            model.set_position(700, 500)
            moves.append(sum(r[0] for r in model.move_to(1000, 500, 40, 20, carrying=True)[1:]))
        self.assertGreater(statistics.median(fixes), 1.4 * statistics.median(moves))

    def test_motion_from_outside_moves_the_hand_on_its_desk(self):
        def lifts(push):
            model = heuristic(SEED, correction=0, desk_width=1600, desk_height=1000)
            model.note_desk(push, 0)
            model.set_position(0, 500)
            return sum(r[0] > LIFT_MS for r in model.move_to(500, 500, 40, 20))

        self.assertEqual(lifts(0), 0)
        self.assertGreater(lifts(2000), 0)


def fixer(trained, seed=SEED, **settings):
    model = trained_mover(seed) if trained else heuristic(seed)
    model.configure(**settings)
    return model


def fix_ms(fix):
    """return how long a fix moves for, leaving out the pause before its first report."""
    return sum(report[0] for report in fix[1:])


class CorrectionTest(unittest.TestCase):
    def test_a_stop_inside_the_target_is_aimed_again_as_often_as_the_user_did(self):
        for share, chance in zip(REAIM_SHARES, REAIM_CHANCES, strict=True):
            seen = (AIM[0] + share * BUTTON[0] / 2, AIM[1])
            fixed = [bool(fixer(False, seed).correct(*seen, *AIM, *BUTTON)) for seed in range(REAIM_TRIALS)]
            self.assertAlmostEqual(sum(fixed) / REAIM_TRIALS, chance, delta=REAIM_DELTA, msg=share)

    def test_a_stop_outside_the_target_is_always_fixed(self):
        for trained in (False, True):
            for seed in range(REAIM_TRIALS // 10):
                fix = fixer(trained, seed).correct(AIM[0] + BUTTON[0] / 2 + 3, AIM[1], *AIM, *BUTTON)
                self.assertEqual(moved(fix), (-BUTTON[0] / 2 - 3, 0))

    def test_a_setting_makes_aiming_again_inside_the_target_repeatable(self):
        seen = (AIM[0] + 5, AIM[1] + 3)
        for reaim, expected in ((0, False), (1, True)):
            for seed in range(REAIM_TRIALS // 10):
                self.assertEqual(bool(fixer(False, seed, reaim=reaim).correct(*seen, *AIM, *BUTTON)), expected)

    def test_a_target_the_hand_keeps_missing_stops_being_fixed(self):
        model = fixer(False)
        model.set_position(0, 500)
        model.move_to(*AIM, *BUTTON)
        missed = (AIM[0] + BUTTON[0], AIM[1])
        fixes = [model.correct(*missed, *AIM, *BUTTON) for _ in range(MAX_CORRECTIONS + 2)]
        self.assertTrue(all(fixes[:MAX_CORRECTIONS]))
        self.assertEqual(fixes[MAX_CORRECTIONS:], [[], []])
        model.move_to(*AIM, *BUTTON)
        self.assertTrue(model.correct(*missed, *AIM, *BUTTON), "a new reach can be fixed again")

    def test_a_small_fix_is_one_quick_stroke_as_the_users_were(self):
        for trained in (False, True):
            for gain in (1.0, SMALL_HOST_GAIN):
                times = []
                for seed in range(REAIM_TRIALS // 10):
                    fix = fixer(trained, seed, gain=gain).correct(AIM[0] + FIX_PX, AIM[1], *AIM, *TINY)
                    self.assertLessEqual(max(r[0] for r in fix[1:]), STROKE_GAP_MS, (trained, gain, fix))
                    times.append(fix_ms(fix))
                self.assertTrue(FIX_MS[0] <= statistics.median(times) <= FIX_MS[1], (trained, gain, times))

    def test_a_trained_hand_settles_after_a_fix_though_its_plan_already_did(self):
        model = fixer(True)
        model.set_position(0, 500)
        model.move_to(*AIM, *BUTTON)
        self.assertEqual(model.settle(), 0)
        model.correct(AIM[0] + BUTTON[0], AIM[1], *AIM, *BUTTON)
        self.assertGreater(model.settle(), 0)

    def test_the_stillness_before_a_press_matches_the_users(self):
        model = heuristic()
        settles = sorted(model.settle() for _ in range(SETTLE_DRAWS))
        for share, recorded in zip((0.1, 0.5, 0.9), RECORDED_SETTLE_MS, strict=True):
            self.assertAlmostEqual(settles[int(share * SETTLE_DRAWS)] / recorded, 1, delta=SETTLE_ERROR, msg=share)


def mac_gain(speed):
    """return pixels per count for a hand at `speed` counts per ms, accelerating as macOS does."""
    return 0.35 + 1.6 * speed / (speed + 1.5)


class Host:
    """a simulated host: it turns each report into pixels by the report's speed, and the screen's
    edges stop the pointer.
    """

    def __init__(self, gain, x=None, y=None, screen=SCREEN):
        self.gain, self.screen = gain, screen
        self.x, self.y = screen[0] / 2 if x is None else x, screen[1] / 2 if y is None else y

    def play(self, reports):
        for wait, dx, dy, *_ in reports:
            gain = self.gain(math.hypot(dx, dy) / max(wait, 1.0))
            self.x = min(max(self.x + dx * gain, 0.0), self.screen[0] - 1)
            self.y = min(max(self.y + dy * gain, 0.0), self.screen[1] - 1)
        return self.x, self.y


class LateHost(Host):
    """a host that times each report by when it arrived, and every sleep before one runs a little
    long, as it does on a real device.
    """

    def __init__(self, gain, slack_ms, **place):
        super().__init__(gain, **place)
        self.rng, self.slack_ms = random.Random(SEED), slack_ms

    def play(self, reports):
        late = [(max(r[0], 1.0) + self.rng.uniform(0, self.slack_ms), *r[1:]) for r in reports]
        return super().play(late)


def on_host(model, host, **settings):
    model.configure(gain=1.0, screen_width=host.screen[0], screen_height=host.screen[1], **settings)
    model.set_position(host.x, host.y)
    return model


def practice(model, host, rounds, seed=SEED, reach=None):
    """reach for targets around the screen, or within `reach` of its middle, looking after each
    reach and fixing any miss, and return how far each reach landed from its target before the fixes.
    """
    rng, misses = random.Random(seed), []
    middle = (host.screen[0] / 2, host.screen[1] / 2)
    spread = reach or (middle[0] - 40, middle[1] - 40)
    for _ in range(rounds):
        target = (middle[0] + rng.uniform(-spread[0], spread[0]), middle[1] + rng.uniform(-spread[1], spread[1]))
        seen = host.play(model.move_to(*target, 40, 20))
        misses.append(math.dist(seen, target))
        for _ in range(LOOKS):
            fix = model.correct(*seen, *target, 40, 20)
            if not fix:
                break
            seen = host.play(fix)
    return misses


def trained_mover(seed=SEED):
    rng = random.Random(1)
    models = {name: random_weights(rng, *SHAPES[name]) for name in ("pointer", "plan")}
    return human.from_export({"models": models}, seed)


def gains(model):
    return [gain for _, gain in model.gain_curve()]


class HostCurveTest(unittest.TestCase):
    def test_reaches_land_on_an_accelerating_host_after_some_looks(self):
        host = Host(mac_gain)
        misses = practice(on_host(heuristic(), host), host, PRACTICE)
        self.assertGreater(misses[0], FIRST_MISS_PX)
        self.assertLess(statistics.median(misses[-LATE:]), LANDED_PX, misses)

    def test_trained_reaches_land_once_the_host_is_learned(self):
        # untrained weights wander far, so the screen is wide enough that no edge stops them
        host = Host(lambda _: 0.5, screen=(WIDE, WIDE))
        misses = practice(on_host(trained_mover(), host), host, LATE, reach=(1000, 600))
        self.assertGreater(misses[0], FIRST_MISS_PX)
        self.assertLess(statistics.median(misses[2:]), LANDED_PX, misses)

    def test_a_host_without_acceleration_keeps_a_flat_curve(self):
        host = Host(lambda _: 0.98)
        model = on_host(heuristic(), host)
        misses = practice(model, host, LATE)
        self.assertTrue(all(abs(gain - 0.98) < 0.01 for gain in gains(model)), gains(model))
        self.assertLess(max(misses[2:]), 2)

    def test_each_report_says_how_far_it_moves_the_pointer(self):
        host = Host(mac_gain)
        model = on_host(heuristic(), host)
        practice(model, host, PRACTICE)
        start = model.position()
        reports = model.move_to(300, 200, 40, 20)
        expected = (start[0] + sum(r[3] for r in reports), start[1] + sum(r[4] for r in reports))
        self.assertAlmostEqual(expected[0], model.position()[0], places=6)
        self.assertAlmostEqual(expected[1], model.position()[1], places=6)
        self.assertLess(math.dist(host.play(reports), expected), DIRECT_PX)

    def test_a_plan_cut_short_teaches_only_what_went_out(self):
        host = Host(lambda _: 0.5, 0, 500)
        model = on_host(heuristic(correction=0, desk_width=0), host)
        reports = model.move_to(2000, 500, 40, 20)
        half = len(reports) // 2
        host.play(reports[:half])
        model.played(half)
        self.assertAlmostEqual(model.position()[0], sum(r[3] for r in reports[:half]), places=6)
        model.see(host.x, host.y)
        self.assertTrue(all(abs(gain - 0.5) < 0.02 for gain in gains(model)), gains(model))

    def test_a_position_from_outside_teaches_nothing(self):
        model = on_host(heuristic(desk_width=0), Host(mac_gain, 0, 500))
        model.move_to(1000, 500, 40, 20)
        model.set_position(500, 500)
        model.correct(500, 500, 900, 500, 40, 20)
        self.assertEqual(set(gains(model)), {1.0})

    def test_motion_the_model_did_not_plan_teaches_nothing(self):
        model = on_host(heuristic(desk_width=0), Host(mac_gain, 0, 500))
        model.move_to(1000, 500, 40, 20)
        model.note_desk(300, 0)
        model.see(700, 500)
        self.assertEqual(set(gains(model)), {1.0})

    def test_a_sighting_needs_no_fix_to_teach(self):
        model = on_host(heuristic(desk_width=0, correction=0), Host(mac_gain, 0, 500))
        model.move_to(1000, 500, 40, 20)
        self.assertIsNone(model.see(700, 500))
        self.assertEqual(model.position(), [700.0, 500.0])
        self.assertLess(max(gains(model)), 0.9)

    def test_setting_the_gain_starts_the_curve_over(self):
        host = Host(mac_gain)
        model = on_host(heuristic(), host)
        practice(model, host, 4)
        self.assertNotEqual(set(gains(model)), {1.0})
        model.configure(gain=0.7)
        self.assertEqual(set(gains(model)), {0.7})

    def test_a_direct_move_goes_at_a_steady_pace(self):
        model = heuristic(gain=0.5)
        model.set_position(0, 0)
        reports = model.move_direct(100, 30, 6, 10)
        self.assertEqual(moved(reports), (200, 60))
        self.assertTrue(all(r[0] == 10 and max(abs(r[1]), abs(r[2])) <= 6 for r in reports))
        host = Host(mac_gain)
        model = on_host(heuristic(), host)
        practice(model, host, PRACTICE)
        self.assertLess(math.dist(host.play(model.move_direct(400, 300, 6, 10)), (400, 300)), DIRECT_PX)

    def test_reports_gathered_to_the_report_interval_survive_late_sleeps(self):
        host = LateHost(mac_gain, SLACK_MS)
        model = on_host(heuristic(), host, report_ms=REPORT_MS)
        practice(model, host, PRACTICE)
        for speed, gain in model.gain_curve():
            if REACH_SPEEDS[0] <= speed <= REACH_SPEEDS[1]:
                self.assertLess(abs(gain / mac_gain(speed) - 1), CURVE_ERROR, model.gain_curve())
        self.assertGreaterEqual(min(r[0] for r in model.move_to(300, 200, 40, 20)), REPORT_MS)

    def test_reaches_stopped_by_an_edge_still_raise_a_curve_that_is_too_low(self):
        # targets near the edges, so while the curve is low every long reach runs into one
        host = Host(mac_gain, screen=SMALL)
        model = on_host(heuristic(variance=0, overshoot=0, bend=0, correction=0, desk_width=0), host)
        for index in range(PRACTICE):
            target = (SMALL[0] / 2, EDGE_TARGETS[index % len(EDGE_TARGETS)])
            seen = host.play(model.move_to(*target, 30, 30))
            for _ in range(LOOKS):
                fix = model.correct(*seen, *target, 30, 30)
                if not fix:
                    break
                seen = host.play(fix)
        for speed, gain in model.gain_curve():
            if REACH_SPEEDS[0] <= speed <= REACH_SPEEDS[1]:
                self.assertLess(abs(gain / mac_gain(speed) - 1), EDGE_CURVE_ERROR, model.gain_curve())

    def test_scroll_drift_moves_the_tracked_pointer(self):
        model = heuristic(gain=1.0)
        model.set_position(500, 500)
        steps = model.scroll_steps(200)
        drift = (sum(s[2] for s in steps), sum(s[3] for s in steps))
        self.assertNotEqual(drift, (0, 0))
        self.assertEqual(model.position(), [500.0 + drift[0], 500.0 + drift[1]])


class ScrollTest(unittest.TestCase):
    def test_a_scroll_always_nets_exactly_what_was_asked(self):
        for seed in range(40):
            steps = heuristic(seed).scroll_steps(-9)
            self.assertEqual(sum(s[1] for s in steps), -9)
            self.assertTrue(all(abs(s[1]) == 1 for s in steps))

    def test_a_scroll_is_never_one_unbroken_motion(self):
        for seed in range(40):
            steps = heuristic(seed).scroll_steps(5)
            self.assertTrue(any(s[0] >= RESET_MS for s in steps), seed)

    def test_some_scrolls_run_past_and_return(self):
        reversed_ones = sum(any(s[1] < 0 for s in heuristic(seed).scroll_steps(8)) for seed in range(200))
        self.assertAlmostEqual(reversed_ones / 200, 0.3, delta=0.1)

    def test_the_hand_drifts_one_way_and_stays_in_the_pane(self):
        steps = heuristic().scroll_steps(200)
        self.assertLessEqual(abs(sum(s[2] for s in steps)), DRIFT_CAP)
        self.assertLessEqual(abs(sum(s[3] for s in steps)), DRIFT_CAP)
        self.assertLessEqual(len({(s[3] > 0) for s in steps if s[3]}), 1)


class TypingTest(unittest.TestCase):
    TEXT = "The quick brown fox, Jumps over the lazy dog! And then it rests"

    def test_typing_always_ends_with_exactly_the_text(self):
        for seed in range(40):
            model = heuristic(seed, typo_rate=0.3)
            self.assertEqual(apply_keys(model.typing(self.TEXT)), self.TEXT, seed)

    def test_mistakes_never_come_in_the_first_letters_of_a_run(self):
        for seed in range(40):
            keys = [e[2] for e in heuristic(seed, typo_rate=1.0).typing("abc") if e[1] == "down"]
            self.assertEqual(keys[0], "a")

    def test_the_median_gap_follows_the_typing_speed(self):
        events = heuristic(typo_rate=0, think_chance=0, wpm=40, variance=0).typing("a" * 400)
        downs = [e[0] for e in events if e[1] == "down"]
        gaps = [b - a for a, b in pairwise(downs)]
        self.assertAlmostEqual(statistics.median(gaps), 300, delta=30)

    def test_shift_is_held_around_a_capital(self):
        events = heuristic(typo_rate=0).typing("aBc")
        keys = [(e[1], e[2]) for e in events]
        down, press = keys.index(("down", "Shift")), keys.index(("down", "B"))
        release, up = keys.index(("up", "B")), keys.index(("up", "Shift"))
        self.assertLess(down, press)
        self.assertLess(release, up)


def usage_of(character):
    """return (modifiers, usage) for a character on a US keyboard."""
    lower = character.lower()
    if lower.isalpha():
        return (SHIFT if character.isupper() else 0), USAGE_A + ord(lower) - ord("a")
    return 0, PLAIN_USAGES[character]


def reports_for(text, modifiers=0):
    """return the press and release report of each character, as a host keyboard sends them."""
    for character in text:
        shift, usage = usage_of(character)
        yield [modifiers | shift, 0, usage, 0, 0, 0, 0, 0]
        yield [0] * 8


def host_text(reports):
    """return the text a host ends up with from the reports it received."""
    text, held = [], set()
    characters = {usage: character for character, usage in PLAIN_USAGES.items()}
    for report in reports:
        for usage in set(report[2:]) - held - {0}:
            if usage == BACKSPACE:
                text.pop()
            elif USAGE_A <= usage < USAGE_A + 26:
                letter = chr(ord("a") + usage - USAGE_A)
                text.append(letter.upper() if report[0] & SHIFT else letter)
            else:
                text.append(characters[usage])
        held = set(report[2:])
    return "".join(text)


def stream(model, reports, idle_ms=0.0):
    """feed reports one at a time, the way a device forwards them, and return every step sent."""
    return [step for report in reports for step in model.key_report(report, idle_ms)]


def trained_typist(seed=SEED):
    from tests.test_e2e import random_export

    model = human.from_export(random_export(), seed)
    model.set_mistake_rate(0.3)
    return model


class KeyStreamTest(unittest.TestCase):
    TEXT = "The quick brown fox jumps over the lazy dog, Again and again 42 times."

    def test_streamed_keys_leave_the_host_with_exactly_what_was_sent(self):
        for seed in range(20):
            for model in (heuristic(seed, typo_rate=0.3), trained_typist(seed)):
                steps = stream(model, reports_for(self.TEXT))
                self.assertEqual(host_text(report for _, report in steps), self.TEXT, seed)
                self.assertGreater(len(steps), 2 * len(self.TEXT), "some mistakes were made")

    def test_a_run_keeps_its_tempo_and_counts_time_already_spent(self):
        model = heuristic(typo_rate=0, think_chance=0, wpm=40, variance=0)
        steps = stream(model, reports_for("a" * 200))
        presses = [wait for (wait, report), (hold, _) in pairwise(steps) if report[2]]
        holds = [hold for (_, report), (hold, _) in pairwise(steps) if report[2]]
        self.assertAlmostEqual(statistics.median(presses[1:]) + statistics.median(holds), 300, delta=30)
        model = heuristic(typo_rate=0, think_chance=0, wpm=40, variance=0)
        late = stream(model, reports_for("aaaa"), idle_ms=400)
        self.assertEqual([wait for wait, report in late if report[2]], [0.0] * 4)

    def test_mistakes_only_hit_plain_letters_from_the_third_of_a_run(self):
        for seed in range(30):
            model = heuristic(seed, typo_rate=1.0)
            self.assertEqual(len(stream(model, reports_for("ab"))), 4, seed)
            self.assertEqual(len(stream(model, reports_for("ccc", modifiers=CONTROL))), 6, seed)
            self.assertEqual(len(stream(model, reports_for("123 "))), 8, seed)
            self.assertGreater(len(stream(model, reports_for("defgh"))), 10, seed)

    def test_a_quiet_second_starts_a_new_run(self):
        model = heuristic(typo_rate=1.0)
        stream(model, reports_for("abcdef"))
        self.assertEqual(len(stream(model, reports_for("ab"), idle_ms=1500)), 4)

    def test_backspace_goes_out_unshifted(self):
        for seed in range(10):
            steps = stream(heuristic(seed, typo_rate=1.0), reports_for("ABCDEFGH"))
            erases = [report for _, report in steps if BACKSPACE in report[2:]]
            self.assertTrue(erases)
            self.assertTrue(all(report[0] == 0 for report in erases))

    def test_live_input_passes_through_untouched(self):
        model = heuristic(typo_rate=1.0)
        for report in reports_for("abcdefgh"):
            self.assertEqual(model.key_report(report, 5.0, live=True), [(0.0, report)])

    def test_a_trained_stream_never_holds_a_key_long_enough_to_repeat(self):
        steps = stream(trained_typist(), reports_for(self.TEXT * 3))
        for (_, report), (wait, _) in pairwise(steps):
            if report[2]:
                self.assertLessEqual(wait, MAX_KEY_HOLD_MS + 1)


if __name__ == "__main__":
    unittest.main()
