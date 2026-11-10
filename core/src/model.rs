//! pointer motion, from exported networks where there are any and hand tuned behavior otherwise.

use crate::behaviors::stroke_reports;
use crate::heuristic::{self, Hand, Report, Tuning};
use crate::host::{self, Host};
use crate::intent::Intents;
use crate::network::Network;
use crate::rng::Rng;
use crate::stream::KeyStream;
use serde_json::Value;
use std::collections::HashMap;
use std::path::Path;

const HEURISTIC: &str = "heuristic";
const POINT_MS: f64 = 8.0;
const REPORT_MS: f64 = 1.0;
const LANDED_PX: f64 = 2.0;
// a pointer this close to an edge may have been stopped there, so it cannot say how far counts go
const EDGE_PX: f64 = 1.0;
// a sighting at an edge is only a lower bound, so it counts for less than a clean one
const EDGE_WEIGHT: f64 = 0.3;
const STEP_MS: f64 = 10.0;
const SCALE_PX: f64 = 1000.0;
pub(crate) const LOG_MS_SCALE: f64 = 8.0;
const LOG_PX_SCALE: f64 = 8.0;
const LOG_SIZE_SCALE: f64 = 6.0;
const LOG_STEPS_SCALE: f64 = 6.0;
const LOG_DISTANCE_SCALE: f64 = 8.0;
const DISTANCE_TO_PX: f64 = 1000.0;
const SHARE_LIMIT: f64 = 6.0;
// each step covers a share of what is left, so a step away lengthens every later one and a stroke
// that keeps turning back runs off without end. the user's strokes strayed past 1.43 times their
// length from where they ended only once in a hundred
const MAX_STRAY: f64 = 1.5;
// the last step lands exactly, so a stroke that fell behind would jump onto its end. the user's last
// step never covered more than 0.39 of a stroke or 92 counts, so a stroke is kept close enough to
// finish in steps no longer than that
const MAX_LAST_SHARE: f64 = 0.4;
const MAX_LAST_COUNTS: f64 = 100.0;
const MIN_DISTANCE: f64 = 1e-3;
const MIN_STEPS: f64 = 2.0;
const MAX_STROKES: usize = 12;
pub(crate) const MAX_STROKE_MS: f64 = 3000.0;
// training cuts a reach at any pause over 800 ms, so the plan never saw a longer gap
const MAX_STROKE_GAP_MS: f64 = 800.0;
// trained motion is in counts. the user's fastest stroke averaged 8.7 counts per ms, and the
// longest one that ended a reach was 2525 counts
const MAX_MEAN_SPEED: f64 = 9.0;
const MAX_LAST_STROKE: f64 = 2600.0;
const MIN_ALONG: f64 = 0.0;
const MAX_ALONG: f64 = 1.5;
const MAX_ACROSS: f64 = 0.25;
const TOUCHING: f64 = 1.0;
// the user aimed again after stopping inside a target this often, by quarters of how far off its
// middle the stop was, always after stopping outside, and at most 10 times a reach in 99 of 100
const REAIM_CHANCES: [f64; 4] = [0.20, 0.36, 0.57, 0.79];
const MAX_CORRECTIONS: usize = 10;
// the user's fixes up to 128 px were single strokes taking about 22 ms * px^0.52
const FIX_STROKE_PX: f64 = 128.0;
const FIX_MS: f64 = 22.0;
const FIX_POWER: f64 = 0.52;
const FIX_SPREAD: f64 = 0.45;
const FIX_MS_LIMITS: (f64, f64) = (15.0, 700.0);

/// one timed pointer position.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Point {
    pub wait_ms: f64,
    pub x: f64,
    pub y: f64,
}

/// how the recorded desktop turned counts into pixels, faster hands getting more pixels per count.
/// a host applies its own acceleration, so this is only for showing motion on a screen like the one
/// it was recorded on.
#[derive(Clone, Debug, Default)]
pub(crate) struct Desktop {
    curve: Vec<(f64, f64)>,
    pixels_per_count: f64,
}

impl Desktop {
    fn from_json(exported: &Value) -> Self {
        let curve: Vec<(f64, f64)> = exported["gain_curve"]
            .as_array()
            .map(|rows| {
                rows.iter()
                    .filter_map(|row| Some((row[0].as_f64()?, row[1].as_f64()?)))
                    .collect()
            })
            .unwrap_or_default();
        let mean = curve.iter().map(|point| point.1).sum::<f64>() / curve.len().max(1) as f64;
        let pixels_per_count = exported["pixels_per_count"].as_f64().unwrap_or(mean);
        Self {
            curve,
            pixels_per_count,
        }
    }

    /// returns pixels per count at a speed in counts per ms, between the recorded points and flat
    /// past either end.
    fn gain_at(&self, speed: f64) -> f64 {
        let after = self.curve.partition_point(|point| point.0 < speed);
        let below = after.checked_sub(1).map(|at| self.curve[at]);
        match (below, self.curve.get(after).copied()) {
            (Some(low), Some(high)) => {
                low.1 + (high.1 - low.1) * (speed - low.0) / (high.0 - low.0).max(f64::EPSILON)
            }
            (Some(only), None) | (None, Some(only)) => only.1,
            (None, None) => 1.0,
        }
    }
}

/// stretches a stroke's time when its path, wandering included, would go faster than a hand can.
/// a duration is planned for the distance between the ends, and the hand has to cover the path.
fn paced(from: (f64, f64), mut points: Vec<Point>) -> Vec<Point> {
    let mut last = from;
    let path: f64 = points
        .iter()
        .map(|point| {
            let step = (point.x - last.0).hypot(point.y - last.1);
            last = (point.x, point.y);
            step
        })
        .sum();
    let ms: f64 = points.iter().map(|point| point.wait_ms).sum();
    let least = path / MAX_MEAN_SPEED;
    if least > ms && ms > 0.0 {
        for point in &mut points {
            point.wait_ms *= least / ms;
        }
    }
    points
}

/// moves each point by a share of how far the path ends from `to`, in proportion to the distance
/// covered so far, so it lands exactly without a jump at the end.
fn land(from: (f64, f64), to: (f64, f64), mut points: Vec<Point>) -> Vec<Point> {
    let Some(end) = points.last().map(|point| (point.x, point.y)) else {
        return points;
    };
    let miss = (to.0 - end.0, to.1 - end.1);
    let total: f64 = std::iter::once(from)
        .chain(points.iter().map(|point| (point.x, point.y)))
        .collect::<Vec<_>>()
        .windows(2)
        .map(|pair| (pair[1].0 - pair[0].0).hypot(pair[1].1 - pair[0].1))
        .sum();
    let (mut covered, mut last) = (0.0, from);
    for point in &mut points {
        covered += (point.x - last.0).hypot(point.y - last.1);
        last = (point.x, point.y);
        let share = if total > 0.0 { covered / total } else { 1.0 };
        (point.x, point.y) = (point.x + miss.0 * share, point.y + miss.1 * share);
    }
    points
}

/// a model is the hand tuned behavior plus any networks. each primitive uses its network if there
/// is one, so the heuristic backend is simply a model with none, and a trained model falls back for
/// whatever it lacks.
pub struct Model {
    pub(crate) networks: HashMap<String, Network>,
    pub(crate) rng: Rng,
    pub(crate) repairs: [f64; 3],
    pub mistake_rate: f64,
    pub tuning: Tuning,
    pub(crate) hand: Hand,
    pub(crate) stream: KeyStream,
    desktop: Desktop,
    pub(crate) host: Host,
    /// every report sent since the pointer was last seen at `origin`, or none once motion the
    /// model did not plan has made the next sighting useless for learning.
    record: Option<Vec<Report>>,
    origin: (f64, f64),
    last: Option<Sent>,
    /// the fidgets network's state through one rest, which any plan that moves the rest ends.
    pub(crate) fidget_state: Option<Vec<f64>>,
    /// fixes since the last reach began.
    corrections: usize,
    /// whether the last plan ended with the stillness before a press, as a trained plan does.
    pub(crate) settled: bool,
    pub(crate) intents: Intents,
    /// whether the caller ever said where the pointer is. until then it is nowhere in particular.
    placed: bool,
    /// where the user's hand rested when a step began, as shares of the screen.
    entries: Vec<(f64, f64)>,
}

/// the last plan handed out, so a caller that cut it short can say how much went out.
struct Sent {
    from: (f64, f64),
    start: usize,
    reports: Vec<Report>,
    keep_rest: bool,
}

pub(crate) fn to_ms(value: f64) -> f64 {
    (value * LOG_MS_SCALE).exp_m1().max(0.0)
}

/// the share of a stroke covered by a share of its time, for a hand moving as smoothly as it can.
fn min_jerk(time: f64) -> f64 {
    time.powi(3) * (10.0 - 15.0 * time + 6.0 * time * time)
}

pub(crate) fn log_size(value: f64) -> f64 {
    value.max(0.0).ln_1p() / LOG_SIZE_SCALE
}

/// returns whether a network trained on anything. with no rows its training loss stays exactly
/// zero, and its random weights must not be mistaken for behavior, however it did on held out data.
fn saw_data(exported: &Value, name: &str) -> bool {
    let Some(last) = exported["report"][name]["history"]
        .as_array()
        .and_then(|history| history.last())
        .and_then(Value::as_array)
    else {
        return true;
    };
    last.first().and_then(Value::as_f64) != Some(0.0)
}

fn entries(exported: &Value) -> Vec<(f64, f64)> {
    exported["entries"]
        .as_array()
        .map(|rows| {
            rows.iter()
                .filter_map(|row| Some((row[0].as_f64()?, row[1].as_f64()?)))
                .collect()
        })
        .unwrap_or_default()
}

/// turns reports into timed positions, gathered a little, because a pointer on screen has no use
/// for one point per millisecond.
fn to_points(start: (f64, f64), reports: &[Report], gain: f64) -> Vec<Point> {
    let (mut x, mut y, mut waited) = (start.0, start.1, 0.0);
    let mut points = Vec::new();
    for (index, report) in reports.iter().enumerate() {
        x += f64::from(report.dx) * gain;
        y += f64::from(report.dy) * gain;
        waited += report.wait_ms;
        if waited >= POINT_MS || index + 1 == reports.len() {
            points.push(Point {
                wait_ms: waited,
                x,
                y,
            });
            waited = 0.0;
        }
    }
    points
}

/// turns timed positions into whole counts about a report apart. counts come from the distance
/// covered so far, so rounding never adds up to an error.
pub(crate) fn to_reports(start: (f64, f64), points: &[Point], gain: f64) -> Vec<Report> {
    let (mut from, mut sent) = (start, (0, 0));
    let (mut reports, mut pending) = (Vec::new(), 0.0);
    for point in points {
        let steps = (point.wait_ms / REPORT_MS).round().max(1.0);
        for step in 1..=(steps as u32) {
            let share = f64::from(step) / steps;
            let at = (
                from.0 + (point.x - from.0) * share,
                from.1 + (point.y - from.1) * share,
            );
            let want = (
                ((at.0 - start.0) / gain).round() as i32,
                ((at.1 - start.1) / gain).round() as i32,
            );
            pending += point.wait_ms / steps;
            if want != sent {
                reports.push(Report {
                    wait_ms: pending,
                    dx: want.0 - sent.0,
                    dy: want.1 - sent.1,
                });
                (sent, pending) = (want, 0.0);
            }
        }
        from = (point.x, point.y);
    }
    reports
}

impl Model {
    /// builds the hand tuned backend, which needs no model file.
    pub fn heuristic(settings: &Value, seed: u64) -> Self {
        let mut tuning = Tuning::default();
        tuning.apply(settings);
        let mut rng = Rng::new(seed);
        let hand = heuristic::new_hand(&mut rng, &tuning);
        let host = Host::flat(tuning.gain);
        Self {
            networks: HashMap::new(),
            rng,
            repairs: [0.0; 3],
            mistake_rate: 0.0,
            tuning,
            hand,
            stream: KeyStream::default(),
            desktop: Desktop::default(),
            host,
            record: Some(Vec::new()),
            origin: (0.0, 0.0),
            last: None,
            fidget_state: None,
            corrections: 0,
            settled: false,
            intents: Intents::default(),
            placed: false,
            entries: Vec::new(),
        }
    }

    pub fn from_json(exported: &Value, seed: u64) -> Result<Self, String> {
        if exported["backend"] == "heuristic" {
            return Ok(Self::heuristic(exported, seed));
        }
        let models = exported["models"]
            .as_object()
            .ok_or("the file has no models")?;
        let networks = models
            .iter()
            .filter(|(name, _)| saw_data(exported, name))
            .map(|(name, weights)| Ok((name.clone(), Network::from_json(weights)?)))
            .collect::<Result<HashMap<_, _>, String>>()?;
        for needed in ["pointer", "plan"] {
            if !networks.contains_key(needed) {
                return Err(format!("the file has no {needed} model"));
            }
        }
        let mut tuning = Tuning::default();
        tuning.apply(exported);
        let mut rng = Rng::new(seed);
        let hand = heuristic::new_hand(&mut rng, &tuning);
        let kinds = &exported["mistakes"];
        let count = |name: &str| kinds[name].as_f64().unwrap_or(0.0);
        let repairs = [
            count("by_backspace"),
            count("by_word"),
            count("by_arrows") + count("by_click"),
        ];
        Ok(Self {
            networks,
            rng,
            repairs,
            mistake_rate: repairs.iter().sum::<f64>() / count("printed").max(1.0),
            host: Host::flat(tuning.gain),
            tuning,
            hand,
            stream: KeyStream::default(),
            desktop: Desktop::from_json(&exported["desktop"]),
            record: Some(Vec::new()),
            origin: (0.0, 0.0),
            last: None,
            fidget_state: None,
            corrections: 0,
            settled: false,
            intents: Intents::default(),
            placed: false,
            entries: entries(exported),
        })
    }

    pub fn from_text(text: &str, seed: u64) -> Result<Self, String> {
        let exported = serde_json::from_str(text).map_err(|error| error.to_string())?;
        Self::from_json(&exported, seed)
    }

    /// loads a model file, or the hand tuned backend from the path `heuristic`.
    pub fn load(path: &Path, seed: u64) -> Result<Self, String> {
        if path == Path::new(HEURISTIC) {
            return Ok(Self::heuristic(&Value::Null, seed));
        }
        let text = std::fs::read_to_string(path).map_err(|error| error.to_string())?;
        let exported = serde_json::from_str(&text).map_err(|error| error.to_string())?;
        Self::from_json(&exported, seed)
    }

    pub fn network(&self, name: &str) -> Option<&Network> {
        self.networks.get(name)
    }

    /// applies host settings. a new gain means a new host, so the learned curve starts over flat.
    pub fn configure(&mut self, settings: &Value) {
        self.tuning.apply(settings);
        if settings["gain"].is_number() {
            self.host = Host::flat(self.tuning.gain);
        }
    }

    /// says where the pointer really is, so the next plan starts from there. this is not a
    /// sighting: a pointer put somewhere from outside teaches nothing about the host. `keep_rest`
    /// leaves the point a resting hand fidgets around, for a nudge that was cut short or not allowed.
    pub fn set_position(&mut self, x: f64, y: f64, keep_rest: bool) {
        self.placed = true;
        (self.hand.x, self.hand.y) = (x, y);
        if !keep_rest {
            (self.hand.rest_x, self.hand.rest_y) = (x, y);
            self.fidget_state = None;
        }
        self.record = Some(Vec::new());
        self.origin = (x, y);
        self.last = None;
    }

    /// records counts the mouse moved on its desk that no plan made, such as live input. the
    /// pointer went somewhere unknown, so the next sighting only says where it is.
    pub fn note_desk(&mut self, dx: f64, dy: f64) {
        heuristic::note_desk(&mut self.hand, dx, dy, &self.tuning);
        self.record = None;
    }

    /// takes a sighting of the pointer: the host's curve learns how far the reports since the last
    /// one went, and plans start from here. the point a resting hand fidgets around stays.
    pub fn see(&mut self, x: f64, y: f64) {
        if let Some(record) = self.record.take()
            && let Some(weight) = self.sighting_weight(&record, (x, y))
        {
            let moved = (x - self.origin.0, y - self.origin.1);
            self.host.learn(&record, moved, weight);
        }
        self.set_position(x, y, true);
    }

    /// returns how much a sighting can teach, or nothing. an edge may have stopped the pointer, so
    /// a sighting there only says it would have gone at least that far. that still teaches when
    /// the curve expected less, because then it is low for certain, and a low curve sends every
    /// long reach into an edge near its target.
    fn sighting_weight(&self, record: &[Report], seen: (f64, f64)) -> Option<f64> {
        let size = (
            self.tuning.screen_width - 1.0,
            self.tuning.screen_height - 1.0,
        );
        let pinned = |at: f64, push: f64, size: f64| {
            (at <= EDGE_PX && push < 0.0) || (at >= size - EDGE_PX && push > 0.0)
        };
        let mut at = self.origin;
        for step in self.host.motion(record) {
            at = (at.0 + step.0, at.1 + step.1);
            if pinned(at.0, step.0, size.0) || pinned(at.1, step.1, size.1) {
                return None;
            }
        }
        let net = (seen.0 - self.origin.0, seen.1 - self.origin.1);
        let expected = (at.0 - self.origin.0, at.1 - self.origin.1);
        let bound = |edge: bool, net: f64, expected: f64| !edge || expected.abs() < net.abs();
        match (pinned(seen.0, net.0, size.0), pinned(seen.1, net.1, size.1)) {
            (false, false) => Some(1.0),
            (x, y) if bound(x, net.0, expected.0) && bound(y, net.1, expected.1) => {
                Some(EDGE_WEIGHT)
            }
            _ => None,
        }
    }

    pub fn position(&self) -> (f64, f64) {
        (self.hand.x, self.hand.y)
    }

    /// puts a pointer the caller never placed where one first shows up: where the user's hand
    /// rested when a step began, or else just inside an edge, as a hand coming in from outside.
    /// one that always starts in the same place is a tell.
    pub(crate) fn enter(&mut self) {
        if self.placed {
            return;
        }
        let at = if self.entries.is_empty() {
            heuristic::entry(&mut self.rng, &self.tuning)
        } else {
            let share = self.entries[self.rng.choose(&vec![1.0; self.entries.len()])];
            let on_screen = |share: f64, size: f64| (share * size).clamp(0.0, size - 1.0);
            (
                on_screen(share.0, self.tuning.screen_width),
                on_screen(share.1, self.tuning.screen_height),
            )
        };
        self.set_position(at.0, at.1, false);
    }

    /// says only the first `count` reports of the last plan went out, so the tracked pointer, the
    /// desk, and what the next sighting learns from all leave out the rest.
    pub fn played(&mut self, count: usize) {
        let Some(sent) = self.last.as_mut() else {
            return;
        };
        if count >= sent.reports.len() {
            return;
        }
        let unsent = host::counts(&sent.reports[count..]);
        sent.reports.truncate(count);
        if let Some(record) = self.record.as_mut() {
            record.truncate(sent.start + count);
        }
        let moved = self.host.image(&sent.reports);
        (self.hand.x, self.hand.y) = (sent.from.0 + moved.0, sent.from.1 + moved.1);
        if !sent.keep_rest {
            (self.hand.rest_x, self.hand.rest_y) = (self.hand.x, self.hand.y);
        }
        heuristic::note_desk(&mut self.hand, -unsent.0, -unsent.1, &self.tuning);
    }

    /// returns reports in whole counts from the tracked position to a target. carrying means a
    /// button is down, so the hand cannot lift or miss. to change target partway, stop sending,
    /// say how many went out with `played`, and call this again.
    pub fn move_to(&mut self, to: (f64, f64), size: (f64, f64), carrying: bool) -> Vec<Report> {
        let from = self.position();
        self.corrections = 0;
        let plan = self.plan_to(to, size, carrying, None);
        self.send(from, to, plan, false)
    }

    /// returns reports carrying what the button holds to `to` in about `ms`, as a drag was timed.
    pub(crate) fn carry(&mut self, to: (f64, f64), ms: f64) -> Vec<Report> {
        let from = self.position();
        self.corrections = 0;
        let plan = self.plan_to(to, (0.0, 0.0), true, Some(ms));
        self.send(from, to, plan, false)
    }

    /// plans a move at the plan gain, before it is fitted to the host's curve. a trained hand plans
    /// as it moved on the recorded desktop, and the host gets the counts that draw the pixel path
    /// it saw there, because a person aims by what they see: a host showing each count larger gets
    /// fewer counts, not the same hand moving faster on screen. a carry takes `carry_ms` if given.
    fn plan_to(
        &mut self,
        to: (f64, f64),
        size: (f64, f64),
        carrying: bool,
        carry_ms: Option<f64>,
    ) -> Vec<Report> {
        self.settled = self.networks.contains_key("plan");
        if !self.settled {
            let tuning = self.planning();
            return heuristic::travel(&mut self.rng, &tuning, &mut self.hand, to, carrying);
        }
        let (from, host_gain) = (self.position(), self.host.plan_gain());
        let (gain, seen) = (self.hand_gain(), self.saw_desktop());
        let counts = ((to.0 - from.0) / gain, (to.1 - from.1) / gain);
        let points = if carrying {
            let ms = carry_ms.unwrap_or_else(|| heuristic::fitts_ms(counts.0.hypot(counts.1)));
            self.count_stroke((0.0, 0.0), counts, ms)
        } else {
            self.count_reach(counts, (size.0 / gain, size.1 / gain))
        };
        let points = self.on_screen(from, gain, points);
        if !seen {
            return to_reports((0.0, 0.0), &points, 1.0);
        }
        to_reports(from, &self.to_pixels(from, to, &points, true), host_gain)
    }

    fn saw_desktop(&self) -> bool {
        self.desktop.pixels_per_count > 0.0 && !self.desktop.curve.is_empty()
    }

    /// returns the pixels per count the recorded hand saw, so trained motion keeps the size it had
    /// on screen there, or the host's gain for a model with no recorded desktop.
    pub(crate) fn hand_gain(&self) -> f64 {
        if self.saw_desktop() {
            self.desktop.pixels_per_count
        } else {
            self.host.plan_gain()
        }
    }

    /// returns the tuning a heuristic plan is made with, at the gain the host's curve plans with.
    pub(crate) fn planning(&self) -> Tuning {
        Tuning {
            gain: self.host.plan_gain(),
            ..self.tuning.clone()
        }
    }

    /// fits a plan to the host's curve so it carries the pointer from `from` to `to`, and sends it.
    pub(crate) fn send(
        &mut self,
        from: (f64, f64),
        to: (f64, f64),
        plan: Vec<Report>,
        keep_rest: bool,
    ) -> Vec<Report> {
        let plan = host::gather(plan, self.tuning.report_ms);
        let reports = self.host.fit(plan, (to.0 - from.0, to.1 - from.1));
        self.track(from, reports, keep_rest)
    }

    /// moves the tracked pointer by the reports about to be sent, keeps them for the next sighting
    /// to learn from, and returns them.
    pub(crate) fn track(
        &mut self,
        from: (f64, f64),
        reports: Vec<Report>,
        keep_rest: bool,
    ) -> Vec<Report> {
        let moved = self.host.image(&reports);
        (self.hand.x, self.hand.y) = (from.0 + moved.0, from.1 + moved.1);
        if !keep_rest {
            (self.hand.rest_x, self.hand.rest_y) = (self.hand.x, self.hand.y);
            self.fidget_state = None;
        }
        let start = self.record.as_ref().map_or(0, Vec::len);
        if let Some(record) = self.record.as_mut() {
            record.extend_from_slice(&reports);
        }
        self.last = Some(Sent {
            from,
            start,
            reports: reports.clone(),
            keep_rest,
        });
        reports
    }

    /// reacts to a look at the screen: takes `seen` as a sighting, and returns the reports that fix
    /// a miss of the target of `size` around `to`, or nothing if the hand presses from there. the
    /// caller does the looking. a fix the user would make in one stroke is one stroke, and a longer
    /// one is a reach, slowed by the heuristic as the correction inside a reach is.
    pub fn correct(&mut self, seen: (f64, f64), to: (f64, f64), size: (f64, f64)) -> Vec<Report> {
        self.fix(seen, to, (to, size), false)
    }

    /// takes `seen` as a sighting and returns the reports from there to `aim`, or nothing if the
    /// hand presses from there, deciding by the target of `size` around `middle`. a carried target
    /// cannot be lifted, so a long fix while carrying is one more carry.
    pub(crate) fn fix(
        &mut self,
        seen: (f64, f64),
        aim: (f64, f64),
        (middle, size): ((f64, f64), (f64, f64)),
        carrying: bool,
    ) -> Vec<Report> {
        self.see(seen.0, seen.1);
        (self.hand.rest_x, self.hand.rest_y) = seen;
        let miss = (aim.0 - seen.0).hypot(aim.1 - seen.1);
        if miss <= LANDED_PX
            || self.corrections >= MAX_CORRECTIONS
            || !self.aims_again(seen, middle, size)
        {
            return Vec::new();
        }
        self.corrections += 1;
        let wait = heuristic::correction_pause(&mut self.rng);
        let mut plan = if miss <= FIX_STROKE_PX {
            self.fix_stroke(seen, aim)
        } else if carrying || self.networks.contains_key("plan") {
            self.plan_to(aim, size, carrying, None)
        } else {
            let tuning = self.planning();
            heuristic::correction(&mut self.rng, &tuning, &mut self.hand, aim)
        };
        if let Some(first) = plan.first_mut() {
            first.wait_ms += wait;
        }
        self.send(seen, aim, plan, false)
    }

    /// returns whether a hand stopped at `seen` aims again at a target of `size` around `to`:
    /// always from outside it, and from inside as often as the user did by how far off the middle.
    fn aims_again(&mut self, seen: (f64, f64), to: (f64, f64), size: (f64, f64)) -> bool {
        let off = |gap: f64, side: f64| gap.abs() / (side / 2.0);
        let share = off(seen.0 - to.0, size.0).max(off(seen.1 - to.1, size.1));
        if share >= 1.0 {
            return true;
        }
        let chance = if self.tuning.reaim >= 0.0 {
            self.tuning.reaim
        } else {
            REAIM_CHANCES[((share * 4.0) as usize).min(3)]
        };
        self.rng.uniform() < chance
    }

    /// returns one stroke straight to `to`, timed as the user's fixes were and eased in and out as
    /// a hand moves, so a few pixels never creep a count at a time.
    pub(crate) fn fix_stroke(&mut self, from: (f64, f64), to: (f64, f64)) -> Vec<Report> {
        self.settled = false;
        let way = (to.0 - from.0, to.1 - from.1);
        let median = FIX_MS * way.0.hypot(way.1).powf(FIX_POWER);
        let (low, high) = FIX_MS_LIMITS;
        let took = heuristic::lognormal(&mut self.rng, (median, FIX_SPREAD, low, high));
        heuristic::note_desk(&mut self.hand, way.0, way.1, &self.tuning);
        let gain = self.host.plan_gain();
        stroke_reports((way.0 / gain, way.1 / gain), took, 0.0, min_jerk)
    }

    /// returns plain reports straight to a point, at most `step` counts an axis every `report_ms`,
    /// for live input that should not be humanized. the host's curve at that pace sets how many
    /// counts it takes.
    pub fn move_direct(&mut self, to: (f64, f64), step: f64, report_ms: f64) -> Vec<Report> {
        let (from, step) = (self.position(), step.max(1.0));
        let gain = self.host.gain_at(step / report_ms.max(REPORT_MS));
        let counts = ((to.0 - from.0) / gain, (to.1 - from.1) / gain);
        let steps = (counts.0.abs().max(counts.1.abs()) / step).ceil().max(1.0);
        let (mut sent, mut wait, mut plan) = ((0, 0), 0.0, Vec::new());
        for index in 1..=(steps as u32) {
            let share = f64::from(index) / steps;
            let want = (
                (counts.0 * share).round() as i32,
                (counts.1 * share).round() as i32,
            );
            wait += report_ms;
            if want != sent {
                plan.push(Report {
                    wait_ms: wait,
                    dx: want.0 - sent.0,
                    dy: want.1 - sent.1,
                });
                (sent, wait) = (want, 0.0);
            }
        }
        self.send(from, to, plan, false)
    }

    /// moves in `ms` from one point to another on screen, ending exactly on it.
    pub fn stroke(&mut self, from: (f64, f64), to: (f64, f64), ms: f64) -> Vec<Point> {
        if !self.networks.contains_key("pointer") {
            let mut hand = Hand {
                x: from.0,
                y: from.1,
                ..self.hand
            };
            let reports = heuristic::travel(&mut self.rng, &self.tuning, &mut hand, to, true);
            self.hand = hand;
            return to_points(from, &reports, self.tuning.gain);
        }
        let gain = self.pixel_gain();
        let counts = ((to.0 - from.0) / gain, (to.1 - from.1) / gain);
        let points = self.count_stroke((0.0, 0.0), counts, ms);
        self.to_pixels(from, to, &points, self.uses_curve())
    }

    /// reaches a target on screen, ending exactly on it.
    pub fn reach(&mut self, from: (f64, f64), to: (f64, f64), size: (f64, f64)) -> Vec<Point> {
        if !self.networks.contains_key("plan") {
            let mut hand = Hand {
                x: from.0,
                y: from.1,
                ..self.hand
            };
            let reports = heuristic::travel(&mut self.rng, &self.tuning, &mut hand, to, false);
            self.hand = hand;
            return to_points(from, &reports, self.tuning.gain);
        }
        let gain = self.pixel_gain();
        let counts = ((to.0 - from.0) / gain, (to.1 - from.1) / gain);
        let points = self.count_reach(counts, (size.0 / gain, size.1 / gain));
        self.to_pixels(from, to, &points, self.uses_curve())
    }

    /// returns the pixels per count a plan on screen starts from: the recorded desktop's when its
    /// curve is on, and the host's gain otherwise.
    fn pixel_gain(&self) -> f64 {
        if self.uses_curve() {
            self.desktop.pixels_per_count
        } else {
            self.tuning.gain
        }
    }

    fn uses_curve(&self) -> bool {
        self.tuning.desktop_curve > 0.0 && !self.desktop.curve.is_empty()
    }

    /// turns a path in counts into pixels, at the recorded desktop's gain for each step's speed when
    /// `curve` is set, and spreads what is left over along the way so the path still ends on `to`.
    /// the host stops a pointer at the edge of the screen, so the path does too, or the reports
    /// would carry it back from where it never went.
    fn to_pixels(
        &self,
        from: (f64, f64),
        to: (f64, f64),
        points: &[Point],
        curve: bool,
    ) -> Vec<Point> {
        let (mut at, mut last) = (from, (0.0, 0.0));
        let mut pixels = Vec::with_capacity(points.len());
        for point in points {
            let step = (point.x - last.0, point.y - last.1);
            let gain = if curve {
                self.desktop
                    .gain_at(step.0.hypot(step.1) / point.wait_ms.max(1.0))
            } else {
                self.tuning.gain
            };
            at = (at.0 + step.0 * gain, at.1 + step.1 * gain);
            last = (point.x, point.y);
            pixels.push(Point {
                wait_ms: point.wait_ms,
                x: at.0,
                y: at.1,
            });
        }
        self.on_screen((0.0, 0.0), 1.0, land(from, to, pixels))
    }

    /// keeps a path from `from`, in units of `gain` pixels, inside the screen.
    fn on_screen(&self, from: (f64, f64), gain: f64, points: Vec<Point>) -> Vec<Point> {
        let size = (
            self.tuning.screen_width - 1.0,
            self.tuning.screen_height - 1.0,
        );
        let keep = |at: f64, from: f64, size: f64| at.min((size - from) / gain).max(-from / gain);
        points
            .into_iter()
            .map(|point| Point {
                x: keep(point.x, from.0, size.0),
                y: keep(point.y, from.1, size.1),
                ..point
            })
            .collect()
    }

    /// moves in `ms` between two points in counts. the network sees only what is left of the
    /// stroke, and the last step lands exactly, so arriving is built in.
    fn count_stroke(&mut self, from: (f64, f64), to: (f64, f64), ms: f64) -> Vec<Point> {
        let Some(net) = self.networks.get("pointer") else {
            return vec![Point {
                wait_ms: ms,
                x: to.0,
                y: to.1,
            }];
        };
        let steps = (ms / STEP_MS).round_ties_even().max(MIN_STEPS) as usize;
        let mut left = ((to.0 - from.0) / SCALE_PX, (to.1 - from.1) / SCALE_PX);
        let length = left.0.hypot(left.1);
        let stride = (length * MAX_LAST_SHARE).min(MAX_LAST_COUNTS / SCALE_PX);
        let (mut at, mut hidden, mut shares) = (from, None::<Vec<f64>>, (0.0, 0.0));
        let mut points = Vec::with_capacity(steps);
        for step in 0..steps {
            let distance = left.0.hypot(left.1).max(MIN_DISTANCE);
            let unit = (left.0 / distance, left.1 / distance);
            let remaining = (steps - step) as f64;
            let inputs = [
                shares.0,
                shares.1,
                remaining / steps as f64,
                (distance * DISTANCE_TO_PX).ln_1p() / LOG_DISTANCE_SCALE,
                (steps as f64).ln() / LOG_STEPS_SCALE,
            ];
            let state = net.step(&inputs, hidden.as_deref());
            let sampled = net.sample(&state, &mut self.rng);
            hidden = Some(state);
            shares = (
                sampled[0].clamp(-SHARE_LIMIT, SHARE_LIMIT),
                sampled[1].clamp(-SHARE_LIMIT, SHARE_LIMIT),
            );
            let need = distance / remaining;
            let mut change = (
                (unit.0 * shares.0 - unit.1 * shares.1) * need,
                (unit.1 * shares.0 + unit.0 * shares.1) * need,
            );
            if step == steps - 1 {
                change = left;
            }
            let after = (left.0 - change.0, left.1 - change.1);
            let farthest = (length * MAX_STRAY).min(stride * (steps - step - 1) as f64);
            let pull = (farthest / after.0.hypot(after.1).max(MIN_DISTANCE)).min(1.0);
            change = (left.0 - after.0 * pull, left.1 - after.1 * pull);
            left = (left.0 - change.0, left.1 - change.1);
            at = (at.0 + change.0 * SCALE_PX, at.1 + change.1 * SCALE_PX);
            points.push(Point {
                wait_ms: STEP_MS,
                x: at.0,
                y: at.1,
            });
        }
        paced(from, points)
    }

    /// lets the plan choose each stroke's time, landing, and pause until it decides to stop, all in
    /// counts from the origin. a last stroke ends on the target by definition, so stopping is what
    /// lands it.
    fn count_reach(&mut self, to: (f64, f64), size: (f64, f64)) -> Vec<Point> {
        let shape = [log_size(size.0), log_size(size.1)];
        let (mut at, mut hidden, mut previous) = ((0.0, 0.0), None::<Vec<f64>>, [0.0; 4]);
        let mut points: Vec<Point> = Vec::new();
        for count in 0..MAX_STROKES {
            let aim = (to.0 - at.0, to.1 - at.1);
            let left = aim.0.hypot(aim.1);
            if left < TOUCHING {
                if let Some(last) = points.last_mut() {
                    (last.x, last.y) = to;
                }
                break;
            }
            let net = &self.networks["plan"];
            let mut inputs = vec![left.ln_1p() / LOG_PX_SCALE, shape[0], shape[1]];
            inputs.extend(previous);
            let state = net.step(&inputs, hidden.as_deref());
            let sampled = net.sample(&state, &mut self.rng);
            previous.copy_from_slice(&sampled);
            let [ms, along, across, gap] = previous;
            let along = along.clamp(MIN_ALONG, MAX_ALONG);
            let across = across.clamp(-MAX_ACROSS, MAX_ACROSS);
            let last = (net.stops(&state, &mut self.rng) && left <= MAX_LAST_STROKE)
                || count == MAX_STROKES - 1;
            hidden = Some(state);
            let end = if last {
                to
            } else {
                (
                    at.0 + along * aim.0 - across * aim.1,
                    at.1 + along * aim.1 + across * aim.0,
                )
            };
            // a duration learned for a small stroke must not carry a long one at impossible speed
            let least = (end.0 - at.0).hypot(end.1 - at.1) / MAX_MEAN_SPEED + STEP_MS;
            points.extend(self.count_stroke(at, end, to_ms(ms).max(least).min(MAX_STROKE_MS)));
            points.push(Point {
                wait_ms: to_ms(gap).min(MAX_STROKE_GAP_MS),
                x: end.0,
                y: end.1,
            });
            at = end;
            if last {
                break;
            }
        }
        points
    }
}
