//! hand tuned behavior for hardware too weak for networks, and for anything no network covers yet.
//! it follows the baseline model in `BASELINES.md`, fit to about two minutes of one person's mouse.
//! positions are pixels and reports are whole mouse counts, joined by a gain that differs by host.

use crate::rng::Rng;
use serde_json::Value;
use std::f64::consts::{PI, TAU};

const STEP_MS: f64 = 1.0;
const MAX_REPORT_GAP_MS: f64 = 20.0;
const MIN_REPORT_COUNTS: f64 = 0.75;
const MAX_REPORT_COUNTS: f64 = 127.0;
const MAX_STROKE_STEPS: usize = 200_000;
const FITTS_SECONDS_PER_BIT: f64 = 0.107;
const FITTS_TARGET_COUNTS: f64 = 30.0;
const PEAK_TO_AVERAGE: f64 = 3.0;
const MIN_MOVE_SPEED: f64 = 500.0;
const MIN_CURVE_FLOOR: f64 = 0.1;
const CURVE_SKEW: f64 = 0.78;
const CURVE_SKEW_SPREAD: f64 = 0.4;
const CURVE_BOOST: f64 = 1.15;
const HUMAN_MIN_DISTANCE: f64 = 20.0;
const MAX_OVERSHOOT: f64 = 115.0;
const UNDERSHOOT_SHARE: f64 = 0.58;
const CORRECTION_SLOWDOWN: f64 = 2.0;
const BEND_MIN: f64 = 0.3;
const MAX_DESK_STROKES: usize = 32;
const MIN_DESK_STROKE: f64 = 80.0;
const STROKE_USE_MIN: f64 = 0.7;
const REPOSITION_MIN: f64 = 0.35;
const REPOSITION_MAX: f64 = 0.75;
const DESK_START_SHARE: f64 = 0.3;
const STROKE_MIN_NOTCHES: usize = 3;
const STROKE_MAX_NOTCHES: usize = 8;
const NOTCH_GAP_MIN: f64 = 8.0;
const NOTCH_GAP_MID: f64 = 12.0;
const NOTCH_GAP_EDGE: f64 = 18.0;
const OVERSCROLL_MIN: usize = 4;
const OVERSCROLL_ODDS: f64 = 0.3;
const MAX_OVERSCROLL: usize = 3;
const DRIFT_CHANCE: f64 = 0.45;
const DRIFT_Y_SHARE: f64 = 0.67;
const LONG_SCROLL: usize = 10;
const LONG_DRIFT_CHANCE: f64 = 0.8;
const LONG_DRIFT_MIN: i64 = 3;
const LONG_DRIFT_MAX: i64 = 7;
const SCROLL_DRIFT_CAP: i32 = 120;
const FIDGET_LEASH: f64 = 10.0;
const FIDGET_MAX: f64 = 17.0;
const PRESS_SPREAD: f64 = 0.14;
const PRESS_LIMIT: f64 = 0.4;
const HOLD_SPREAD: f64 = 0.25;
const KEYSTROKES_PER_WORD: f64 = 5.0;
const MAX_GAP_RATIO: f64 = 4.0;
const SPACE_PAUSE: f64 = 1.5;
const SENTENCE_PAUSE: f64 = 3.0;
const THINK_PAUSE: f64 = 5.0;
const NOTICE_PAUSE: f64 = 3.0;
const TYPO_MIN_RUN: i64 = 3;
const TYPO_RUN_SPREAD: i64 = 2;
const ROWS: [&str; 3] = ["qwertyuiop", "asdfghjkl", "zxcvbnm"];

/// a lognormal draw with its limits, as (median, spread, low, high).
type Span = (f64, f64, f64, f64);
const LIFT: Span = (148.0, 0.5, 60.0, 350.0);
const CORRECTION_PAUSE: Span = (102.0, 0.7, 40.0, 300.0);
// the user's last motion to press ran 28, 104, and 296 ms at p10, p50, and p90. a lognormal through
// the outer two has its middle at 91
const SETTLE: Span = (91.0, 0.92, 15.0, 800.0);
const DWELL: Span = (105.0, 0.8, 34.0, 262.0);
// the user's pauses when a new step of a task began, across kinds of action: medians ran from 169
// ms between mouse actions to 1.4 s from mouse to keys, with tails past 5 s
pub(crate) const NEW_STEP_PAUSE: Span = (600.0, 1.0, 50.0, 20000.0);
const STROKE_PAUSE: Span = (205.0, 0.35, 150.0, 450.0);
// the recorded hand nudged once per 9.8 s of idle time on average, and nudges much closer than 2 s
// read as constant motion
const FIDGET_GAP: Span = (8200.0, 0.6, 2000.0, MAX_FIDGET_GAP_MS);
// the user's 168 recorded shortcuts, fit at p10 and p90: from the last modifier down to the key,
// from the key up to the modifier, which always came up after it, and between two modifiers, of
// which there were only 5
pub(crate) const CHORD_LEAD: Span = (333.0, 0.78, 40.0, 3000.0);
pub(crate) const CHORD_LAG: Span = (103.0, 0.93, 10.0, 3000.0);
pub(crate) const CHORD_GAP: Span = (90.0, 1.45, 10.0, 600.0);
// the user's 116 recorded double clicks, fit at p10 and p90: the first hold, shorter than a single
// click's, the time up between the presses, never under 26 ms, and the longer second hold
pub(crate) const DOUBLE_FIRST_HOLD: Span = (89.0, 0.23, 40.0, 250.0);
pub(crate) const DOUBLE_UP: Span = (58.0, 0.47, 25.0, 250.0);
pub(crate) const DOUBLE_SECOND_HOLD: Span = (125.0, 0.14, 60.0, 400.0);
pub(crate) const MAX_FIDGET_GAP_MS: f64 = 28000.0;
const FIDGET_SIZE: Span = (8.0, 0.7, 1.0, FIDGET_MAX);
// 20 of the user's 22 recorded mouse holds on the hold drill moved while the button was down, in
// 102 bursts fit here at their log mean and spread: a still of 604 ms at the median before each, 16
// counts long over 70 ms. no hold strayed past 221 counts from its press
// the same holds let go 293, 439, and 1077 ms after the bar turned green at p10, p50, and p90, and 16
// held with the space key 320, 454, and 730, never sooner than 283
pub(crate) const CUE_REACTION_MOUSE: Span = (439.0, 0.51, 280.0, 3300.0);
pub(crate) const CUE_REACTION_KEY: Span = (454.0, 0.32, 280.0, 800.0);
const WAVER_GAP: Span = (640.0, 0.9, 80.0, 6000.0);
const WAVER_SIZE: Span = (15.0, 1.04, 1.0, 120.0);
const WAVER_STEP_MS: f64 = 4.4;
const WAVER_LEASH_COUNTS: f64 = 110.0;
// the user's 12 recorded presses with a modifier held, fit at p10 and p90: from the modifier going
// down to the press, often before the reach began, and from the release to the modifier coming up
pub(crate) const MODIFIER_LEAD: Span = (268.0, 1.42, 30.0, 3000.0);
pub(crate) const MODIFIER_LAG: Span = (175.0, 1.3, 20.0, 3000.0);
// nothing recorded types a character missing from the keyboard, so these are guesses: a pause to
// recall how it is made, and the gap from press to press between the keys that make it
pub(crate) const RECALL_PAUSE: Span = (700.0, 0.5, 200.0, 4000.0);
pub(crate) const COMPOSE_GAP: Span = (180.0, 0.35, 60.0, 600.0);
// a pointer first seen comes in from outside, just inside an edge other than the top, where a
// window's title or a browser's toolbar sits, and away from the corners
const ENTRY_INSET_PX: f64 = 2.0;
const ENTRY_ALONG: (f64, f64) = (0.15, 0.85);

/// everything a host can adjust.
#[derive(Clone, Debug)]
pub struct Tuning {
    pub variance: f64,
    pub gain: f64,
    pub speed: f64,
    pub jitter: f64,
    pub easing: f64,
    pub bend: f64,
    pub correction: f64,
    pub overshoot: f64,
    pub click_drift: f64,
    pub desk_width: f64,
    pub desk_height: f64,
    pub screen_width: f64,
    pub screen_height: f64,
    pub wpm: f64,
    pub key_sigma: f64,
    pub think_chance: f64,
    pub typo_rate: f64,
    pub double_share: f64,
    pub click_hold_min: f64,
    pub click_hold_max: f64,
    pub key_hold_min: f64,
    pub key_hold_max: f64,
    /// 1 turns counts into pixels the way the recorded desktop did, for showing a trained model on
    /// a screen with no acceleration of its own. hosts leave it at 0.
    pub desktop_curve: f64,
    /// the device's report interval. plans gather their reports to it, and 0 leaves them 1 ms apart.
    pub report_ms: f64,
    /// 0 keeps the hand tuned nudges of a resting hand even when the model has a fidgets network.
    pub trained_fidgets: f64,
    /// the chance that a hand seen inside its target aims again. below 0 it is the user's, by how
    /// far off the middle the hand is, and 0 or 1 make a test repeatable.
    pub reaim: f64,
    /// how far in pixels a resting hand may stray from where the pointer was left, because a
    /// caller may press wherever it left it. below 0 each backend keeps its own.
    pub leash: f64,
    /// the host's longest time from press to press that still makes a double click.
    pub double_click_ms: f64,
    /// how the host makes accented letters: "dead" for us international dead keys, "compose" for
    /// a compose key, "option" for macOS, or empty to send the character as one key.
    pub accents: String,
}

impl Default for Tuning {
    fn default() -> Self {
        Self {
            variance: 0.25,
            gain: 1.0,
            speed: 6000.0,
            jitter: 0.35,
            easing: 0.85,
            bend: 0.15,
            correction: 0.34,
            overshoot: 0.06,
            click_drift: 0.13,
            desk_width: 1600.0,
            desk_height: 1000.0,
            screen_width: 2560.0,
            screen_height: 1440.0,
            wpm: 40.0,
            key_sigma: 0.35,
            think_chance: 0.02,
            typo_rate: 0.01,
            double_share: 0.3,
            click_hold_min: 75.0,
            click_hold_max: 125.0,
            key_hold_min: 40.0,
            key_hold_max: 110.0,
            desktop_curve: 0.0,
            report_ms: 0.0,
            trained_fidgets: 1.0,
            reaim: -1.0,
            leash: -1.0,
            double_click_ms: 500.0,
            accents: String::new(),
        }
    }
}

impl Tuning {
    /// applies any settings named in a json object, and ignores the rest.
    pub fn apply(&mut self, settings: &Value) {
        let fields: [(&str, &mut f64); 28] = [
            ("variance", &mut self.variance),
            ("gain", &mut self.gain),
            ("speed", &mut self.speed),
            ("jitter", &mut self.jitter),
            ("easing", &mut self.easing),
            ("bend", &mut self.bend),
            ("correction", &mut self.correction),
            ("overshoot", &mut self.overshoot),
            ("click_drift", &mut self.click_drift),
            ("desk_width", &mut self.desk_width),
            ("desk_height", &mut self.desk_height),
            ("screen_width", &mut self.screen_width),
            ("screen_height", &mut self.screen_height),
            ("wpm", &mut self.wpm),
            ("key_sigma", &mut self.key_sigma),
            ("think_chance", &mut self.think_chance),
            ("typo_rate", &mut self.typo_rate),
            ("double_share", &mut self.double_share),
            ("click_hold_min", &mut self.click_hold_min),
            ("click_hold_max", &mut self.click_hold_max),
            ("key_hold_min", &mut self.key_hold_min),
            ("key_hold_max", &mut self.key_hold_max),
            ("desktop_curve", &mut self.desktop_curve),
            ("report_ms", &mut self.report_ms),
            ("trained_fidgets", &mut self.trained_fidgets),
            ("reaim", &mut self.reaim),
            ("leash", &mut self.leash),
            ("double_click_ms", &mut self.double_click_ms),
        ];
        for (name, field) in fields {
            if let Some(value) = settings[name].as_f64() {
                *field = value;
            }
        }
        if let Some(accents) = settings["accents"].as_str() {
            self.accents = accents.to_string();
        }
    }
}

/// one hardware report: the wait before it, and whole counts of motion.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Report {
    pub wait_ms: f64,
    pub dx: i32,
    pub dy: i32,
}

/// one wheel notch, with any drift of the hand that comes with it.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ScrollStep {
    pub wait_ms: f64,
    pub notch: i32,
    pub dx: i32,
    pub dy: i32,
}

/// where the pointer and the mouse are. a caller that sees the real position reports it here.
#[derive(Clone, Copy, Debug, Default)]
pub struct Hand {
    pub x: f64,
    pub y: f64,
    pub rest_x: f64,
    pub rest_y: f64,
    pub desk_x: f64,
    pub desk_y: f64,
}

pub fn lognormal(rng: &mut Rng, (median, spread, low, high): Span) -> f64 {
    (median * (spread * rng.gauss(0.0, 1.0)).exp()).clamp(low, high)
}

pub fn varied(rng: &mut Rng, value: f64, spread: f64) -> f64 {
    value * (1.0 + spread * (rng.uniform() * 2.0 - 1.0))
}

fn between(rng: &mut Rng, (low, high): (f64, f64)) -> f64 {
    low + (high - low) * rng.uniform()
}

fn sign(rng: &mut Rng) -> f64 {
    if rng.uniform() < 0.5 { -1.0 } else { 1.0 }
}

/// draws a whole number from low to high, both included.
fn whole(rng: &mut Rng, low: i64, high: i64) -> i64 {
    low + (rng.uniform() * (high - low + 1) as f64) as i64
}

/// shapes the speed along one stroke: slow off the mark, up to its peak, slow into the end.
struct SpeedCurve {
    floor: f64,
    skew: f64,
    boost: f64,
}

impl SpeedCurve {
    fn roll(rng: &mut Rng, tuning: &Tuning) -> Self {
        Self {
            floor: (1.0 - varied(rng, tuning.easing, tuning.variance)).clamp(MIN_CURVE_FLOOR, 1.0),
            skew: varied(rng, CURVE_SKEW, CURVE_SKEW_SPREAD),
            boost: varied(rng, CURVE_BOOST, tuning.variance),
        }
    }

    fn factor(&self, progress: f64) -> f64 {
        let bell = (PI * progress.clamp(0.0, 1.0).powf(self.skew)).sin();
        1.0 / (self.floor + (1.0 - self.floor) * self.boost * bell).min(1.0)
    }
}

fn move_speed(rng: &mut Rng, distance: f64, tuning: &Tuning) -> f64 {
    let seconds = FITTS_SECONDS_PER_BIT * (distance.max(1.0) / FITTS_TARGET_COUNTS + 1.0).log2();
    varied(rng, PEAK_TO_AVERAGE * distance / seconds, tuning.variance)
        .max(MIN_MOVE_SPEED)
        .min(tuning.speed)
}

/// returns up to chunk counts toward a target, never passing it. exactly half a count rounds down,
/// or the pointer would step back and forth over the spot.
fn step_toward(distance: f64, gain: f64, chunk: i32) -> i32 {
    let counts = ((distance.abs() / gain - 0.5).ceil() as i32).min(chunk);
    if distance < 0.0 { -counts } else { counts }
}

/// the reports so far, and the wait that the next one has to carry.
#[derive(Default)]
pub struct Trail {
    pub reports: Vec<Report>,
    pending: f64,
}

/// plays one stroke to a point under one speed curve, bowing to one side and ending on the spot.
pub fn stroke(
    rng: &mut Rng,
    tuning: &Tuning,
    hand: &mut Hand,
    way: (f64, f64),
    (slow, bend): (f64, f64),
    trail: &mut Trail,
) {
    let curve = SpeedCurve::roll(rng, tuning);
    let (gain, limit) = (tuning.gain, MAX_REPORT_COUNTS as i32);
    let leg = (way.0 - hand.x).abs().max((way.1 - hand.y).abs()).max(1.0);
    let length = (way.0 - hand.x).hypot(way.1 - hand.y).max(1.0);
    let side = (-(way.1 - hand.y) / length, (way.0 - hand.x) / length);
    let peak = move_speed(rng, leg, tuning) / slow;
    let (mut carry_x, mut carry_y, mut elapsed) = (0.0, 0.0, STEP_MS);
    for _ in 0..MAX_STROKE_STEPS {
        let left = (way.0 - hand.x, way.1 - hand.y);
        if step_toward(left.0, gain, limit) == 0 && step_toward(left.1, gain, limit) == 0 {
            return;
        }
        let progress = 1.0 - left.0.abs().max(left.1.abs()) / leg;
        let speed = peak / curve.factor(progress);
        if speed * elapsed / 1000.0 < MIN_REPORT_COUNTS {
            elapsed += STEP_MS;
            continue;
        }
        let offset = bend * 4.0 * progress * (1.0 - progress);
        let aim_x = (way.0 + side.0 * offset).clamp(0.0, tuning.screen_width - 1.0);
        let aim_y = (way.1 + side.1 * offset).clamp(0.0, tuning.screen_height - 1.0);
        let (mut rest_x, mut rest_y) = (aim_x - hand.x, aim_y - hand.y);
        if step_toward(rest_x, gain, limit) == 0 && step_toward(rest_y, gain, limit) == 0 {
            (rest_x, rest_y) = left;
        }
        let major = rest_x.abs().max(rest_y.abs()).max(1.0);
        // a hand is never smooth from one report to the next, though the stroke averages out
        let jittered = speed * (tuning.jitter * rng.gauss(0.0, 1.0)).exp();
        let seconds = elapsed.min(MAX_REPORT_GAP_MS) / 1000.0;
        let chunk = (jittered * seconds).round().clamp(1.0, MAX_REPORT_COUNTS);
        carry_x += chunk * rest_x.abs() / major;
        carry_y += chunk * rest_y.abs() / major;
        let (whole_x, whole_y) = (carry_x.trunc(), carry_y.trunc());
        (carry_x, carry_y) = (carry_x - whole_x, carry_y - whole_y);
        let dx = step_toward(rest_x, gain, whole_x as i32);
        let dy = step_toward(rest_y, gain, whole_y as i32);
        if dx == 0 && dy == 0 {
            elapsed += STEP_MS;
            continue;
        }
        trail.reports.push(Report {
            wait_ms: trail.pending + elapsed,
            dx,
            dy,
        });
        trail.pending = 0.0;
        elapsed = STEP_MS;
        hand.x += f64::from(dx) * gain;
        hand.y += f64::from(dy) * gain;
    }
}

/// returns how far the mouse can travel along a direction before leaving the desk.
fn room(hand: &Hand, along: (f64, f64), tuning: &Tuning) -> f64 {
    let limit = |position: f64, direction: f64, size: f64| {
        if direction > 0.0 {
            (size / 2.0 - position) / direction
        } else if direction < 0.0 {
            (-size / 2.0 - position) / direction
        } else {
            f64::INFINITY
        }
    };
    limit(hand.desk_x, along.0, tuning.desk_width).min(limit(
        hand.desk_y,
        along.1,
        tuning.desk_height,
    ))
}

fn clamp_desk(hand: &mut Hand, tuning: &Tuning) {
    hand.desk_x = hand
        .desk_x
        .clamp(-tuning.desk_width / 2.0, tuning.desk_width / 2.0);
    hand.desk_y = hand
        .desk_y
        .clamp(-tuning.desk_height / 2.0, tuning.desk_height / 2.0);
}

/// records motion the mouse made on the desk, such as a drag.
pub fn note_desk(hand: &mut Hand, dx: f64, dy: f64, tuning: &Tuning) {
    if tuning.desk_width > 0.0 && tuning.desk_height > 0.0 {
        hand.desk_x += dx;
        hand.desk_y += dy;
        clamp_desk(hand, tuning);
    }
}

/// breaks a reach into (dx, dy, lift) strokes that fit the desk. the position survives between
/// reaches, so the same reach can take one stroke or three depending on where the hand ended up.
fn desk_plan(
    rng: &mut Rng,
    tuning: &Tuning,
    hand: &mut Hand,
    reach: (f64, f64),
) -> Vec<(f64, f64, bool)> {
    let (mut dx, mut dy) = reach;
    if tuning.desk_width <= 0.0 || tuning.desk_height <= 0.0 {
        return vec![(dx, dy, false)];
    }
    let mut strokes = Vec::new();
    for _ in 0..MAX_DESK_STROKES {
        let distance = dx.hypot(dy);
        if distance == 0.0 {
            break;
        }
        let along = (dx / distance, dy / distance);
        let space = room(hand, along, tuning);
        if distance <= space {
            break;
        }
        let share = STROKE_USE_MIN + (1.0 - STROKE_USE_MIN) * rng.uniform();
        let length = (space * share).max(MIN_DESK_STROKE).min(distance);
        strokes.push((along.0 * length, along.1 * length, true));
        note_desk(hand, along.0 * length, along.1 * length, tuning);
        (dx, dy) = (dx - along.0 * length, dy - along.1 * length);
        let back = tuning
            .desk_width
            .min(tuning.desk_height / along.1.abs().max(1e-9))
            * (REPOSITION_MIN + (REPOSITION_MAX - REPOSITION_MIN) * rng.uniform());
        hand.desk_x -= along.0 * back;
        hand.desk_y -= along.1 * back;
        clamp_desk(hand, tuning);
    }
    note_desk(hand, dx, dy, tuning);
    strokes.push((dx, dy, false));
    strokes
}

fn clamp_screen(tuning: &Tuning, point: (f64, f64)) -> (f64, f64) {
    (
        point.0.clamp(0.0, tuning.screen_width - 1.0).round(),
        point.1.clamp(0.0, tuning.screen_height - 1.0).round(),
    )
}

/// returns where a reach lands when it misses, past the target or short of it. the recorded hand
/// fell short more often than it overshot.
fn aim_error(
    rng: &mut Rng,
    tuning: &Tuning,
    hand: &Hand,
    to: (f64, f64),
    overshoot: f64,
) -> Option<(f64, f64)> {
    let distance = (to.0 - hand.x).hypot(to.1 - hand.y);
    if overshoot <= 0.0 || distance < HUMAN_MIN_DISTANCE {
        return None;
    }
    let along = ((to.0 - hand.x) / distance, (to.1 - hand.y) / distance);
    let reach = (distance * overshoot).min(MAX_OVERSHOOT);
    let past = reach * (0.5 + rng.uniform() / 2.0);
    let drift = past * (rng.uniform() / 2.0 - 0.25);
    let landing = clamp_screen(
        tuning,
        (
            to.0 + along.0 * past - along.1 * drift,
            to.1 + along.1 * past + along.0 * drift,
        ),
    );
    if rng.uniform() < UNDERSHOOT_SHARE {
        return Some(clamp_screen(
            tuning,
            (2.0 * to.0 - landing.0, 2.0 * to.1 - landing.1),
        ));
    }
    Some(landing)
}

fn reach_way(
    rng: &mut Rng,
    tuning: &Tuning,
    hand: &mut Hand,
    way: (f64, f64),
    slow: f64,
    trail: &mut Trail,
) {
    let strokes = desk_plan(rng, tuning, hand, (way.0 - hand.x, way.1 - hand.y));
    let last = strokes.len() - 1;
    for (index, (dx, dy, lift)) in strokes.into_iter().enumerate() {
        let end = if index < last {
            (hand.x + dx, hand.y + dy)
        } else {
            way
        };
        let bend =
            sign(rng) * dx.hypot(dy) * tuning.bend * (BEND_MIN + (1.0 - BEND_MIN) * rng.uniform());
        stroke(rng, tuning, hand, end, (slow, bend), trail);
        if lift {
            trail.pending += lognormal(rng, LIFT);
        }
    }
}

/// reaches a point the way a hand does: strokes the desk allows, and sometimes a miss and a slower
/// correction. it never lifts or misses when `carrying`, because a button is down.
pub fn travel(
    rng: &mut Rng,
    tuning: &Tuning,
    hand: &mut Hand,
    to: (f64, f64),
    carrying: bool,
) -> Vec<Report> {
    let mut trail = Trail::default();
    if carrying {
        let (x, y) = (hand.x, hand.y);
        stroke(rng, tuning, hand, to, (1.0, 0.0), &mut trail);
        note_desk(hand, hand.x - x, hand.y - y, tuning);
        return trail.reports;
    }
    let overshoot = varied(rng, tuning.overshoot, tuning.variance);
    let slower = varied(rng, CORRECTION_SLOWDOWN, tuning.variance).max(1.0);
    let landing = (rng.uniform() < tuning.correction)
        .then(|| aim_error(rng, tuning, hand, to, overshoot))
        .flatten();
    if let Some(miss) = landing {
        reach_way(rng, tuning, hand, miss, 1.0, &mut trail);
        trail.pending += lognormal(rng, CORRECTION_PAUSE);
        reach_way(rng, tuning, hand, to, slower, &mut trail);
    } else {
        reach_way(rng, tuning, hand, to, 1.0, &mut trail);
    }
    trail.reports
}

/// fixes a miss seen after a reach, slower than the reach was, as the correction leg of `travel`
/// is. it cannot miss again.
pub fn correction(rng: &mut Rng, tuning: &Tuning, hand: &mut Hand, to: (f64, f64)) -> Vec<Report> {
    let mut trail = Trail::default();
    let slower = varied(rng, CORRECTION_SLOWDOWN, tuning.variance).max(1.0);
    reach_way(rng, tuning, hand, to, slower, &mut trail);
    trail.reports
}

/// starts a hand somewhere near the middle of its desk.
pub fn new_hand(rng: &mut Rng, tuning: &Tuning) -> Hand {
    Hand {
        desk_x: tuning.desk_width * DESK_START_SHARE * (rng.uniform() - 0.5),
        desk_y: tuning.desk_height * DESK_START_SHARE * (rng.uniform() - 0.5),
        ..Hand::default()
    }
}

/// returns where a pointer first appears: just inside the left, right, or bottom edge.
pub fn entry(rng: &mut Rng, tuning: &Tuning) -> (f64, f64) {
    let (width, height) = (tuning.screen_width, tuning.screen_height);
    let along = ENTRY_ALONG.0 + (ENTRY_ALONG.1 - ENTRY_ALONG.0) * rng.uniform();
    match rng.choose(&[1.0; 3]) {
        0 => (ENTRY_INSET_PX, height * along),
        1 => (width - 1.0 - ENTRY_INSET_PX, height * along),
        _ => (width * along, height - 1.0 - ENTRY_INSET_PX),
    }
}

pub fn correction_pause(rng: &mut Rng) -> f64 {
    lognormal(rng, CORRECTION_PAUSE)
}

pub fn settle(rng: &mut Rng) -> f64 {
    lognormal(rng, SETTLE)
}

pub fn dwell(rng: &mut Rng) -> f64 {
    lognormal(rng, DWELL)
}

pub fn press_offset(rng: &mut Rng) -> (f64, f64) {
    let mut one = || {
        rng.gauss(0.0, PRESS_SPREAD)
            .clamp(-PRESS_LIMIT, PRESS_LIMIT)
    };
    (one(), one())
}

pub fn click_hold(rng: &mut Rng, tuning: &Tuning) -> f64 {
    between(rng, (tuning.click_hold_min, tuning.click_hold_max))
}

/// returns how long a stroke of this many counts takes, by fitts's law.
pub fn fitts_ms(distance: f64) -> f64 {
    FITTS_SECONDS_PER_BIT * (distance.max(1.0) / FITTS_TARGET_COUNTS + 1.0).log2() * 1000.0
}

pub fn hold_time(rng: &mut Rng, wanted: f64) -> f64 {
    varied(rng, wanted, HOLD_SPREAD)
}

/// shifts the pointer a single count under the finger, which is all the recorded hand ever did.
pub fn click_drift(rng: &mut Rng, tuning: &Tuning, hand: &mut Hand) -> (i32, i32) {
    if rng.uniform() >= tuning.click_drift {
        return (0, 0);
    }
    let count = sign(rng) as i32;
    let (dx, dy) = if rng.uniform() < 0.5 {
        (count, 0)
    } else {
        (0, count)
    };
    hand.x += f64::from(dx) * tuning.gain;
    hand.y += f64::from(dy) * tuning.gain;
    (dx, dy)
}

fn scroll_strokes(rng: &mut Rng, mut count: usize) -> Vec<usize> {
    let mut sizes = Vec::new();
    while count > 0 {
        let mut size = whole(rng, STROKE_MIN_NOTCHES as i64, STROKE_MAX_NOTCHES as i64) as usize;
        if size >= count {
            size = count;
            if sizes.is_empty() && count > STROKE_MIN_NOTCHES {
                size = whole(rng, 1, count as i64 - 1) as usize;
            }
        }
        sizes.push(size);
        count -= size;
    }
    sizes
}

fn notch_gap(rng: &mut Rng, index: usize, size: usize) -> f64 {
    let edge = (2.0 * (index as f64 + 0.5) / size as f64 - 1.0).abs();
    between(rng, (NOTCH_GAP_MIN, NOTCH_GAP_MID)) + NOTCH_GAP_EDGE * edge * edge
}

/// breaks a scroll into strokes of a finger. a wheel is never turned in one unbroken motion, and
/// the way back after an overscroll is its own stroke.
pub fn scroll_waits(rng: &mut Rng, forward: usize, back: usize) -> Vec<f64> {
    let mut sizes = scroll_strokes(rng, forward);
    if back > 0 {
        sizes.push(back);
    }
    let mut waits = Vec::new();
    for (stroke, size) in sizes.into_iter().enumerate() {
        for index in 0..size {
            waits.push(if index > 0 {
                notch_gap(rng, index, size)
            } else if stroke > 0 {
                lognormal(rng, STROKE_PAUSE)
            } else {
                0.0
            });
        }
    }
    waits
}

/// returns how many extra notches a scroll runs past where it was heading, and comes back.
pub fn overscroll(rng: &mut Rng, count: usize) -> usize {
    if count >= OVERSCROLL_MIN && rng.uniform() < OVERSCROLL_ODDS {
        whole(rng, 1, MAX_OVERSCROLL as i64) as usize
    } else {
        0
    }
}

/// adds the hand's drift to a scroll, in one direction, because the finger pulls a resting hand.
pub fn scroll_steps(rng: &mut Rng, total: i32, waits: &[f64], back: usize) -> Vec<ScrollStep> {
    let count = waits.len() - back;
    let direction = total.signum();
    let (lean_x, lean_y) = (sign(rng) as i32, sign(rng) as i32);
    let long = total.unsigned_abs() as usize >= LONG_SCROLL;
    let (mut x, mut y) = (0, 0);
    let mut steps = Vec::with_capacity(waits.len());
    for (index, wait_ms) in waits.iter().enumerate() {
        let (chance, size) = if long {
            (
                LONG_DRIFT_CHANCE,
                whole(rng, LONG_DRIFT_MIN, LONG_DRIFT_MAX) as i32,
            )
        } else {
            (DRIFT_CHANCE, 1)
        };
        let (mut dx, mut dy) = (0, 0);
        if rng.uniform() < chance {
            if rng.uniform() < DRIFT_Y_SHARE {
                dy = lean_y * size;
            } else {
                dx = lean_x * size;
            }
        }
        // the hand wanders further on a long scroll, but not out of the pane being scrolled
        if (x + dx).abs() > SCROLL_DRIFT_CAP {
            dx = 0;
        }
        if (y + dy).abs() > SCROLL_DRIFT_CAP {
            dy = 0;
        }
        (x, y) = (x + dx, y + dy);
        let notch = if index < count { direction } else { -direction };
        steps.push(ScrollStep {
            wait_ms: *wait_ms,
            notch,
            dx,
            dy,
        });
    }
    steps
}

/// returns how far in pixels a resting hand may stray from where the pointer was left: the host's
/// setting, or the backend's own.
pub(crate) fn leash_px(tuning: &Tuning, own: f64) -> f64 {
    if tuning.leash >= 0.0 {
        tuning.leash
    } else {
        own
    }
}

/// how a hand's small motions go: the still before each, its size in counts, the time per count,
/// and how far in pixels it strays from home by its own habit.
struct Nudging {
    gap: Span,
    size: Span,
    step_ms: f64,
    leash: f64,
}

/// returns the wait before a small nudge of a resting hand, and the nudge, heading back once it
/// has strayed from where the pointer was left.
pub fn fidget(rng: &mut Rng, tuning: &Tuning, hand: &mut Hand) -> Vec<Report> {
    let resting = Nudging {
        gap: FIDGET_GAP,
        size: FIDGET_SIZE,
        step_ms: STEP_MS,
        leash: FIDGET_LEASH,
    };
    let home = (hand.rest_x, hand.rest_y);
    nudge(rng, tuning, hand, home, &resting)
}

/// returns the wait before the next burst of a hand holding a button down, and the burst, which
/// heads back once it has strayed from `home`, where the press began.
pub fn waver(rng: &mut Rng, tuning: &Tuning, hand: &mut Hand, home: (f64, f64)) -> Vec<Report> {
    let holding = Nudging {
        gap: WAVER_GAP,
        size: WAVER_SIZE,
        step_ms: WAVER_STEP_MS,
        leash: WAVER_LEASH_COUNTS * tuning.gain,
    };
    nudge(rng, tuning, hand, home, &holding)
}

fn nudge(
    rng: &mut Rng,
    tuning: &Tuning,
    hand: &mut Hand,
    home: (f64, f64),
    kind: &Nudging,
) -> Vec<Report> {
    let wait = lognormal(rng, kind.gap);
    let mut size = lognormal(rng, kind.size);
    let mut angle = TAU * rng.uniform();
    let leash = leash_px(tuning, kind.leash);
    let reach = size * tuning.gain;
    let (end_x, end_y) = (hand.x + reach * angle.cos(), hand.y + reach * angle.sin());
    if (end_x - home.0).hypot(end_y - home.1) > leash {
        angle = (home.1 - hand.y).atan2(home.0 - hand.x);
        let back = (home.0 - hand.x).hypot(home.1 - hand.y);
        size = size.min(back.max(leash.min(kind.leash)) / tuning.gain);
    }
    let (mut reports, mut sent_x, mut sent_y, mut pending) = (Vec::new(), 0, 0, wait);
    for step in 1..=(size as i32) {
        let want_x = (f64::from(step) * angle.cos()).round() as i32;
        let want_y = (f64::from(step) * angle.sin()).round() as i32;
        let (dx, dy) = (want_x - sent_x, want_y - sent_y);
        if dx != 0 || dy != 0 {
            reports.push(Report {
                wait_ms: pending + kind.step_ms,
                dx,
                dy,
            });
            pending = 0.0;
            hand.x += f64::from(dx) * tuning.gain;
            hand.y += f64::from(dy) * tuning.gain;
            note_desk(hand, f64::from(dx), f64::from(dy), tuning);
            (sent_x, sent_y) = (want_x, want_y);
        }
    }
    reports
}

pub(crate) fn pause_after(character: char) -> f64 {
    match character {
        ' ' => SPACE_PAUSE,
        '.' | '\n' | '!' | '?' => SENTENCE_PAUSE,
        _ => 1.0,
    }
}

pub(crate) fn notice_pause(rng: &mut Rng, tuning: &Tuning) -> f64 {
    varied(rng, NOTICE_PAUSE, tuning.variance)
}

pub(crate) fn neighbor(rng: &mut Rng, letter: char) -> Option<char> {
    let lower = letter.to_ascii_lowercase();
    let row: Vec<char> = ROWS
        .iter()
        .find(|row| row.contains(lower))?
        .chars()
        .collect();
    let at = row.iter().position(|key| *key == lower)?;
    let near: Vec<char> = [at.checked_sub(1), Some(at + 1)]
        .into_iter()
        .flatten()
        .filter_map(|index| row.get(index).copied())
        .collect();
    let chosen = near[rng.choose(&vec![1.0; near.len()])];
    Some(if letter.is_uppercase() {
        chosen.to_ascii_uppercase()
    } else {
        chosen
    })
}

/// one run's character: people type some bursts faster or sloppier than others.
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Run {
    pub tempo: f64,
    pub typo: f64,
    pub double: f64,
    think: f64,
    pub min_run: i64,
}

/// draws a log-normal gap before a press, the right-skewed shape of measured keystroke timing.
/// `pause` stretches it after a word or a sentence.
pub(crate) fn key_gap(rng: &mut Rng, tuning: &Tuning, run: &Run, pause: f64) -> f64 {
    let delay = 60000.0 / (tuning.wpm * KEYSTROKES_PER_WORD);
    let spread = (tuning.key_sigma * rng.gauss(0.0, 1.0)).exp();
    let gap = delay * run.tempo * spread.clamp(1.0 / MAX_GAP_RATIO, MAX_GAP_RATIO) * pause;
    if rng.uniform() < run.think {
        gap + varied(rng, THINK_PAUSE, tuning.variance) * gap
    } else {
        gap
    }
}

pub(crate) fn key_hold(rng: &mut Rng, tuning: &Tuning, run: &Run) -> f64 {
    between(rng, (tuning.key_hold_min, tuning.key_hold_max)) * run.tempo
}

impl Run {
    pub(crate) fn roll(rng: &mut Rng, tuning: &Tuning) -> Self {
        let spread = tuning.variance;
        let spare = if spread > 0.0 {
            whole(rng, 0, TYPO_RUN_SPREAD)
        } else {
            0
        };
        Self {
            tempo: varied(rng, 1.0, spread),
            typo: varied(rng, tuning.typo_rate, spread).min(1.0),
            double: varied(rng, tuning.double_share, spread).min(1.0),
            think: varied(rng, tuning.think_chance, spread).min(1.0),
            min_run: TYPO_MIN_RUN + spare,
        }
    }
}

/// paces presses one at a time. the gap before a press follows what came before it.
struct Typist<'a> {
    rng: &'a mut Rng,
    tuning: &'a Tuning,
    run: Run,
    now: f64,
    pause: f64,
    pressed: bool,
    events: Vec<(f64, bool, String)>,
}

impl Typist<'_> {
    fn press(&mut self, key: &str, after: f64) {
        if self.pressed {
            self.now += key_gap(self.rng, self.tuning, &self.run, self.pause);
        }
        self.pressed = true;
        self.pause = varied(self.rng, after, self.tuning.variance);
        let hold = key_hold(self.rng, self.tuning, &self.run);
        self.events.push((self.now, true, key.to_string()));
        self.events.push((self.now + hold, false, key.to_string()));
    }

    fn erase(&mut self) {
        self.pause = notice_pause(self.rng, self.tuning);
        self.press("Backspace", 1.0);
    }
}

/// returns (at_ms, down, key) for some text, always ending with exactly that text. a neighboring
/// key goes in ahead of the real press, and a doubled letter follows it. mistakes wait until a run
/// shows the host is taking text, because a mistyped shortcut cannot be undone.
pub fn typing(rng: &mut Rng, tuning: &Tuning, text: &str) -> Vec<(f64, bool, String)> {
    let run = Run::roll(rng, tuning);
    let mut typist = Typist {
        rng,
        tuning,
        run,
        now: 0.0,
        pause: 1.0,
        pressed: false,
        events: Vec::new(),
    };
    let mut typed = 0;
    for character in text.chars() {
        typed += 1;
        let key = if character == '\n' {
            "Enter".to_string()
        } else {
            character.to_string()
        };
        let after = pause_after(character);
        let mistake = character.is_ascii_alphabetic()
            && typed >= typist.run.min_run
            && typist.rng.uniform() < typist.run.typo;
        let doubled = mistake && typist.rng.uniform() < typist.run.double;
        if mistake
            && !doubled
            && let Some(wrong) = neighbor(typist.rng, character)
        {
            typist.press(&wrong.to_string(), 1.0);
            typist.erase();
        }
        typist.press(&key, after);
        if doubled {
            typist.press(&key, 1.0);
            typist.erase();
        }
    }
    typist.events
}
