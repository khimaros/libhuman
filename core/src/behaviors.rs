//! every primitive beyond pointer motion: clicks, drags, holds, pauses, scrolling, and typing with
//! its mistakes and repairs. each draws from its own trained network.

use crate::accents::{self, Press};
use crate::heuristic::{self, Report, ScrollStep};
use crate::host;
use crate::model::{LOG_MS_SCALE, MAX_STROKE_MS, Model, Point, log_size, to_ms, to_reports};

const LOG_PX_SCALE: f64 = 8.0;
const LOG_COUNT_SCALE: f64 = 3.0;
const NOTCH_SCALE: f64 = 4.0;
const MAX_BURST_INDEX: f64 = 20.0;
const MAX_OFFSET: f64 = 0.45;
const MAX_GAP_MS: f64 = 1500.0;
// the user never held a typed key past 240 ms, and a host starts repeating one at about 500
const MAX_KEY_HOLD_MS: f64 = 300.0;
const MAX_NOTICE_MS: f64 = 4000.0;
// the mixtures' widest parts reach minutes, past anything recorded, so a click is drawn again until
// it fits: under android's 400 ms long press, the 5 s training cut leaves at, and the host's double
// click window. 0.3% of the user's clicks were held longer than 400 ms
const MAX_CLICK_HOLD_MS: f64 = 400.0;
const MAX_LEAVE_MS: f64 = 5000.0;
// the user's recorded holds never lasted past 1.65 times their cue, and every cue asked for 5 to 10 s,
// so a shorter cue is past anything the holds network saw
const MAX_HOLD_SHARE: f64 = 2.0;
// a double click that would not fit the host's window keeps its first hold to this share of it,
// and the button is never up less than the user's shortest, or a host may read one long press
const DOUBLE_HOLD_SHARE: f64 = 0.5;
const MIN_DOUBLE_UP_MS: f64 = 25.0;
// the user's shortest presses, single or double, were over 50 ms, and a host may miss a press far
// shorter, so no draw holds a button less than this
const MIN_PRESS_MS: f64 = 40.0;
const REDRAWS: usize = 8;
// training keeps no pause between actions over a minute, and splits scrolling into bursts at gaps
// over 700 ms, so a wider draw is past anything it saw
const MAX_PAUSE_MS: f64 = 60000.0;
const MAX_NOTCH_GAP_MS: f64 = 700.0;
const MAX_ERASED: i64 = 6;
// no wait in a recorded shortcut ran past this, and training keeps no modifier held around a press
// longer
const MAX_CHORD_MS: f64 = 3000.0;
const MAX_MODIFIER_MS: f64 = 3000.0;
const NAVIGATION: [&str; 8] = [
    "ArrowLeft",
    "ArrowRight",
    "ArrowUp",
    "ArrowDown",
    "Home",
    "End",
    "PageUp",
    "PageDown",
];
const KEYS: &str = " abcdefghijklmnopqrstuvwxyz0123456789.,;:'\"-_=+/\\()[]{}<>!?@#$%^&*~`|";
const ROWS: [&str; 3] = ["qwertyuiop", "asdfghjkl", "zxcvbnm"];
const KINDS: [&str; 3] = ["mouse", "key", "wheel"];
const SHIFTED: &str = "~!@#$%^&*()_+{}|:\"<>?";
const SHIFT_LEAD: (f64, f64) = (20.0, 60.0);
const SHIFT_LAG: (f64, f64) = (10.0, 40.0);
const SHIFT_JOIN_MS: f64 = 400.0;
// a press drift has no timing of its own, so it counts as a slow report
const DRIFT_WAIT_MS: f64 = 10.0;
// the largest a resting hand's nudge gets in the recordings, and how often one sends a report.
// recorded nudges go about 16 px and never come back, so the leash allows one of the largest
const MAX_FIDGET_COUNTS: f64 = 60.0;
const TRAINED_LEASH_PX: f64 = 25.0;
// recorded nudges take up to about 150 ms, so one taking longer than this is a bad draw
const MAX_NUDGE_MS: f64 = 1000.0;
// enough that a diagonal step still rounds to a whole count
const SMALLEST_NUDGE_COUNTS: f64 = 1.5;
const NUDGE_STEP_MS: f64 = 8.0;
// an average adult reading silently, for a model with no recorded reading
const READING_WPM: f64 = 238.0;
const MS_PER_MINUTE: f64 = 60000.0;
// a reading path is made every 50 ms in shares of the passage, scaled as training scaled them, and
// kept within a quarter of the passage of it
const READ_STEP_MS: f64 = 50.0;
const READ_SCALE: f64 = 10.0;
const READ_MARGIN: f64 = 0.25;

/// turns a nudge that would leave the leash around the rest point back toward it, as the heuristic
/// does. `off` is the hand's offset from rest, in counts.
fn leashed(
    off: (f64, f64),
    unit: (f64, f64),
    reach: f64,
    (gain, leash): (f64, f64),
) -> ((f64, f64), f64) {
    let end = (off.0 + unit.0 * reach, off.1 + unit.1 * reach);
    if end.0.hypot(end.1) * gain <= leash {
        return (unit, reach);
    }
    let home = off.0.hypot(off.1);
    let back = if home > 0.0 {
        (-off.0 / home, -off.1 / home)
    } else {
        unit
    };
    (back, reach.min(home.max(leash / gain)))
}

/// spreads a short stroke of `way` counts over `took` ms after waiting `gap`, with `ease` giving the
/// share covered by each share of the time.
pub(crate) fn stroke_reports(
    way: (f64, f64),
    took: f64,
    gap: f64,
    ease: fn(f64) -> f64,
) -> Vec<Report> {
    let steps = (took / NUDGE_STEP_MS)
        .round()
        .clamp(1.0, way.0.hypot(way.1).round().max(1.0));
    let (mut sent, mut wait, mut plan) = ((0, 0), gap, Vec::new());
    for step in 1..=(steps as u32) {
        let share = ease(f64::from(step) / steps);
        let want = (
            (way.0 * share).round() as i32,
            (way.1 * share).round() as i32,
        );
        wait += took / steps;
        if want != sent {
            plan.push(Report {
                wait_ms: wait,
                dx: want.0 - sent.0,
                dy: want.1 - sent.1,
            });
            (sent, wait) = (want, 0.0);
        }
    }
    plan
}

/// describes a shortcut as training does: modifiers beyond one, and whether its key is a
/// character, moves the caret, or is another key such as backspace.
fn chord_inputs(modifiers: usize, key: &str) -> [f64; 4] {
    let single = key.chars().count() == 1;
    let moves = NAVIGATION.contains(&key);
    let flag = |on: bool| f64::from(u8::from(on));
    [
        modifiers.saturating_sub(1) as f64,
        flag(single),
        flag(moves),
        flag(!single && !moves),
    ]
}

/// returns the hand's drift during a scroll as reports, each waiting since the last drift.
pub(crate) fn drift_reports(steps: &[ScrollStep]) -> Vec<Report> {
    let (mut drift, mut wait) = (Vec::new(), 0.0);
    for step in steps {
        wait += step.wait_ms;
        if step.dx != 0 || step.dy != 0 {
            drift.push(Report {
                wait_ms: wait,
                dx: step.dx,
                dy: step.dy,
            });
            wait = 0.0;
        }
    }
    drift
}

/// one key going down or up.
#[derive(Clone, Debug, PartialEq)]
pub struct KeyEvent {
    pub at_ms: f64,
    pub down: bool,
    pub key: String,
}

/// what the keys network carries from one key to the next.
#[derive(Clone, Debug, Default)]
pub(crate) struct KeyMemory {
    hidden: Option<Vec<f64>>,
    previous: usize,
    gap: f64,
    hold: f64,
}

/// a step of typing, before it has any timing.
enum Stroke {
    Key(String),
    Notice(f64),
    WordErase,
}

fn needs_shift(key: &str) -> bool {
    let mut letters = key.chars();
    match (letters.next(), letters.next()) {
        (Some(letter), None) => letter.is_uppercase() || SHIFTED.contains(letter),
        _ => false,
    }
}

fn key_token(key: &str) -> usize {
    match key {
        "Backspace" => KEYS.len() + 1,
        "Enter" => KEYS.len() + 2,
        _ if key.chars().count() != 1 => KEYS.len(),
        _ => KEYS.find(&key.to_lowercase()).unwrap_or(KEYS.len()),
    }
}

fn typed(character: char) -> String {
    if character == '\n' {
        "Enter".to_string()
    } else {
        character.to_string()
    }
}

impl Model {
    fn once(&mut self, name: &str, inputs: &[f64]) -> Result<Vec<f64>, String> {
        let net = self
            .networks
            .get(name)
            .ok_or(format!("the file has no {name} model"))?;
        Ok(net.once(inputs, &mut self.rng))
    }

    /// draws times from a network until all of them fit under their limits, as the recordings did,
    /// and clamps the last draw if none does.
    fn within(
        &mut self,
        name: &str,
        inputs: &[f64],
        limits: &[(usize, f64)],
    ) -> Result<Vec<f64>, String> {
        let mut sampled = self.once(name, inputs)?;
        for _ in 1..REDRAWS {
            if limits.iter().all(|&(at, most)| to_ms(sampled[at]) <= most) {
                break;
            }
            sampled = self.once(name, inputs)?;
        }
        let clamped = |&(at, most): &(usize, f64)| to_ms(sampled[at]).min(most);
        Ok(limits.iter().map(clamped).collect())
    }

    /// returns where in a target to press, as shares of its size from the middle.
    pub fn press_offset(&mut self, width: f64, height: f64) -> Result<(f64, f64), String> {
        if !self.networks.contains_key("clicks") {
            return Ok(heuristic::press_offset(&mut self.rng));
        }
        let inputs = [log_size(width), log_size(height), 1.0, 0.0, 0.0];
        let sampled = self.once("clicks", &inputs)?;
        Ok((
            sampled[0].clamp(-MAX_OFFSET, MAX_OFFSET),
            sampled[1].clamp(-MAX_OFFSET, MAX_OFFSET),
        ))
    }

    /// returns how long a press is held and how long the hand stays after release.
    pub fn click_times(
        &mut self,
        width: f64,
        height: f64,
        button: usize,
    ) -> Result<(f64, f64), String> {
        if !self.networks.contains_key("clicks") {
            let hold = heuristic::click_hold(&mut self.rng, &self.tuning);
            return Ok((hold, heuristic::dwell(&mut self.rng)));
        }
        let is = |number: usize| f64::from(u8::from(button == number));
        let inputs = [log_size(width), log_size(height), is(0), is(1), is(2)];
        let limits = [(2, MAX_CLICK_HOLD_MS), (3, MAX_LEAVE_MS)];
        let times = self.within("clicks", &inputs, &limits)?;
        Ok((times[0].max(MIN_PRESS_MS), times[1]))
    }

    /// returns the time from the first press of a double click to the second.
    pub fn double_gap(&mut self, width: f64) -> Result<f64, String> {
        let (first, up, _) = self.double_times(width)?;
        Ok(first + up)
    }

    /// returns a double click's first hold, the time the button is up between its presses, and its
    /// second hold. together they stay a double click, and the button is always up long enough for
    /// a host to see it let go.
    pub fn double_times(&mut self, width: f64) -> Result<(f64, f64, f64), String> {
        let window = self.tuning.double_click_ms;
        let mut drawn = self.draw_double(width)?;
        for _ in 1..REDRAWS {
            if drawn.0 + drawn.1 < window {
                break;
            }
            drawn = self.draw_double(width)?;
        }
        let (first, up, second) = drawn;
        if first + up < window {
            return Ok(drawn);
        }
        let first = first.min(window * DOUBLE_HOLD_SHARE);
        let up = (window - first - 1.0).max(MIN_DOUBLE_UP_MS);
        Ok((first, up, second))
    }

    fn draw_double(&mut self, width: f64) -> Result<(f64, f64, f64), String> {
        if !self.networks.contains_key("doubles") {
            let first = heuristic::lognormal(&mut self.rng, heuristic::DOUBLE_FIRST_HOLD);
            let up = heuristic::lognormal(&mut self.rng, heuristic::DOUBLE_UP);
            let second = heuristic::lognormal(&mut self.rng, heuristic::DOUBLE_SECOND_HOLD);
            return Ok((first, up, second));
        }
        let times = self.once("doubles", &[log_size(width)])?;
        let held = |value: f64| to_ms(value).clamp(MIN_PRESS_MS, MAX_CLICK_HOLD_MS);
        Ok((
            held(times[0]),
            to_ms(times[1]).max(MIN_DOUBLE_UP_MS),
            held(times[2]),
        ))
    }

    /// returns the wait between stopping and pressing. a trained plan already ends with it, and a
    /// fix after it does not.
    pub fn settle(&mut self) -> f64 {
        if self.settled {
            0.0
        } else {
            heuristic::settle(&mut self.rng)
        }
    }

    /// returns the counts a hand moves during a press, usually none.
    pub fn click_drift(&mut self) -> (i32, i32) {
        let from = self.position();
        let (dx, dy) = heuristic::click_drift(&mut self.rng, &self.tuning, &mut self.hand);
        if dx != 0 || dy != 0 {
            let drift = Report {
                wait_ms: DRIFT_WAIT_MS,
                dx,
                dy,
            };
            self.track(from, vec![drift], true);
        }
        (dx, dy)
    }

    /// returns one nudge of a resting hand, its first wait the gap since the last. the caller
    /// decides when one is allowed.
    pub fn fidget(&mut self) -> Vec<Report> {
        let (from, tuning) = (self.position(), self.planning());
        let plan = if self.networks.contains_key("fidgets") && self.tuning.trained_fidgets > 0.0 {
            self.trained_fidget(self.hand_gain(), tuning.gain)
        } else {
            heuristic::fidget(&mut self.rng, &tuning, &mut self.hand)
        };
        let to = self.position();
        self.send(from, to, plan, true)
    }

    /// returns the next burst of a hand holding a button down, its first wait the still before it,
    /// kept near `home`, where the press began.
    pub fn waver(&mut self, home: (f64, f64)) -> Vec<Report> {
        let (from, tuning) = (self.position(), self.planning());
        let plan = heuristic::waver(&mut self.rng, &tuning, &mut self.hand, home);
        let to = self.position();
        self.send(from, to, plan, true)
    }

    /// samples the next nudge of this rest from where the hand is against its rest point, in the
    /// recorded hand's counts, and sends the host the counts that make it as large on screen as it
    /// was there. a leash still holds, so an odd draw cannot walk the hand away.
    fn trained_fidget(&mut self, hand_gain: f64, gain: f64) -> Vec<Report> {
        let off = (
            (self.hand.x - self.hand.rest_x) / hand_gain,
            (self.hand.y - self.hand.rest_y) / hand_gain,
        );
        let signed = |value: f64| value.signum() * value.abs().ln_1p() / LOG_COUNT_SCALE;
        let first = f64::from(u8::from(self.fidget_state.is_none()));
        let net = &self.networks["fidgets"];
        let state = net.step(
            &[first, signed(off.0), signed(off.1)],
            self.fidget_state.as_deref(),
        );
        let sampled = net.sample(&state, &mut self.rng);
        self.fidget_state = Some(state);
        let reach = (sampled[1] * LOG_COUNT_SCALE)
            .exp_m1()
            .clamp(1.0, MAX_FIDGET_COUNTS);
        let length = sampled[2].hypot(sampled[3]);
        let unit = if length > 0.0 {
            (sampled[2] / length, sampled[3] / length)
        } else {
            (1.0, 0.0)
        };
        let leash = heuristic::leash_px(&self.tuning, TRAINED_LEASH_PX);
        let (unit, reach) = leashed(off, unit, reach, (hand_gain, leash));
        // a nudge too small to send a count is still a nudge, or its wait would be lost with it
        let reach = (reach * hand_gain / gain).max(SMALLEST_NUDGE_COUNTS);
        let wait = to_ms(sampled[0]).min(heuristic::MAX_FIDGET_GAP_MS);
        let way = (unit.0 * reach, unit.1 * reach);
        let took = to_ms(sampled[4]).min(MAX_NUDGE_MS);
        let plan = stroke_reports(way, took, wait, |share| share);
        let moved = host::counts(&plan);
        (self.hand.x, self.hand.y) = (self.hand.x + moved.0 * gain, self.hand.y + moved.1 * gain);
        heuristic::note_desk(&mut self.hand, moved.0, moved.1, &self.tuning);
        plan
    }

    /// returns the notches of a signed scroll, with any overscroll and drift of the hand. the drift
    /// moves the tracked pointer and the desk.
    pub fn scroll_steps(&mut self, total: i32) -> Result<Vec<ScrollStep>, String> {
        let count = total.unsigned_abs() as usize;
        let back = heuristic::overscroll(&mut self.rng, count);
        let waits = if self.networks.contains_key("scroll") {
            self.scroll(count + 2 * back)?
        } else {
            heuristic::scroll_waits(&mut self.rng, count + back, back)
        };
        let steps = heuristic::scroll_steps(&mut self.rng, total, &waits, back);
        self.follow_drift(&steps);
        Ok(steps)
    }

    fn follow_drift(&mut self, steps: &[ScrollStep]) {
        let drift = drift_reports(steps);
        if drift.is_empty() {
            return;
        }
        let (dx, dy) = host::counts(&drift);
        heuristic::note_desk(&mut self.hand, dx, dy, &self.tuning);
        let from = self.position();
        self.track(from, drift, false);
    }

    /// returns the wait before moving, the time spent moving, and the wait before release.
    pub fn drag_times(
        &mut self,
        distance: f64,
        width: f64,
        height: f64,
    ) -> Result<(f64, f64, f64), String> {
        if !self.networks.contains_key("drags") {
            let before = heuristic::settle(&mut self.rng);
            let after = heuristic::settle(&mut self.rng);
            return Ok((
                before,
                heuristic::fitts_ms(distance / self.host.plan_gain()),
                after,
            ));
        }
        let inputs = [
            distance.ln_1p() / LOG_PX_SCALE,
            log_size(width),
            log_size(height),
        ];
        let limits = [(0, MAX_LEAVE_MS), (1, MAX_STROKE_MS), (2, MAX_LEAVE_MS)];
        let times = self.within("drags", &inputs, &limits)?;
        Ok((times[0], times[1], times[2]))
    }

    /// returns how long reading a passage of `words` takes, in ms.
    pub fn read_time(&mut self, words: f64) -> Result<f64, String> {
        if !self.networks.contains_key("reading") {
            let ms = words.max(1.0) * MS_PER_MINUTE / READING_WPM;
            return Ok(heuristic::varied(&mut self.rng, ms, self.tuning.variance));
        }
        Ok(to_ms(self.once("reading", &[log_size(words)])?[0]))
    }

    /// returns the pointer's path on screen while a passage is read for `ms`, from `from`. the
    /// passage is (left, top, width, height) with `lines` lines of text. a reader's hand follows
    /// the text, so the path is made in the passage's own units and kept near it. with no network,
    /// the hand keeps still, as it does for many readers.
    pub fn read_path(
        &mut self,
        from: (f64, f64),
        passage: [f64; 4],
        lines: f64,
        ms: f64,
    ) -> Vec<Point> {
        let Some(net) = self.networks.get("read_paths") else {
            return vec![Point {
                wait_ms: ms,
                x: from.0,
                y: from.1,
            }];
        };
        let [left, top, width, height] = passage;
        let (width, height) = (width.max(1.0), height.max(1.0));
        let lines = lines.max(1.0).ln_1p() / LOG_COUNT_SCALE;
        let steps = (ms / READ_STEP_MS).round().max(1.0);
        let (mut u, mut v) = ((from.0 - left) / width, (from.1 - top) / height);
        let (mut hidden, mut points) = (None::<Vec<f64>>, Vec::with_capacity(steps as usize));
        for step in 0..(steps as usize) {
            let state = net.step(&[u, v, step as f64 / steps, lines], hidden.as_deref());
            let sampled = net.sample(&state, &mut self.rng);
            hidden = Some(state);
            u = (u + sampled[0] / READ_SCALE).clamp(-READ_MARGIN, 1.0 + READ_MARGIN);
            v = (v + sampled[1] / READ_SCALE).clamp(-READ_MARGIN, 1.0 + READ_MARGIN);
            points.push(Point {
                wait_ms: ms / steps,
                x: left + u * width,
                y: top + v * height,
            });
        }
        points
    }

    /// returns the reports that move the pointer as a reader's hand does over a passage for `ms`,
    /// from the tracked position. a hand that keeps still sends none.
    pub fn read(&mut self, passage: [f64; 4], lines: f64, ms: f64) -> Vec<Report> {
        let from = self.position();
        let points = self.read_path(from, passage, lines, ms);
        let to = points.last().map_or(from, |point| (point.x, point.y));
        let plan = to_reports(from, &points, self.host.plan_gain());
        self.send(from, to, plan, false)
    }

    /// returns how long a hold really lasts when a cue asks for `wanted`. with no recordings of
    /// holds yet, it spreads around the cue.
    pub fn hold_time(&mut self, wanted: f64, key: bool) -> Result<f64, String> {
        if !self.networks.contains_key("holds") {
            return Ok(heuristic::hold_time(&mut self.rng, wanted));
        }
        let inputs = [wanted.ln_1p() / LOG_MS_SCALE, f64::from(u8::from(key))];
        Ok(self.within("holds", &inputs, &[(0, wanted * MAX_HOLD_SHARE)])?[0])
    }

    /// returns how long after a cue the hand lets go of a hold, as the user let go once the hold
    /// drill's bar turned green. the holds network learned the whole hold, whose spread at the
    /// drill's cues is wider than the lateness itself, so this is fit to the releases directly.
    pub fn cue_reaction(&mut self, key: bool) -> f64 {
        let span = match key {
            true => heuristic::CUE_REACTION_KEY,
            false => heuristic::CUE_REACTION_MOUSE,
        };
        heuristic::lognormal(&mut self.rng, span)
    }

    /// returns the pause between two kinds of action, given how much just appeared. keys or notches
    /// in a row within one step are timed by their own flow, and the pauses network never saw them.
    pub fn pause(
        &mut self,
        before: &str,
        after: &str,
        shown: f64,
        new_step: bool,
    ) -> Result<f64, String> {
        if before == after && before != "mouse" && !new_step {
            return Ok(0.0);
        }
        if !self.networks.contains_key("pauses") {
            return Ok(if new_step {
                heuristic::lognormal(&mut self.rng, heuristic::NEW_STEP_PAUSE)
            } else if before != after {
                heuristic::dwell(&mut self.rng)
            } else {
                0.0
            });
        }
        let flag = |kind: &str, key: &str| f64::from(u8::from(kind == key));
        let mut inputs: Vec<f64> = KINDS.iter().map(|key| flag(before, key)).collect();
        inputs.extend(KINDS.iter().map(|key| flag(after, key)));
        inputs.extend([log_size(shown), f64::from(u8::from(new_step))]);
        Ok(self.within("pauses", &inputs, &[(0, MAX_PAUSE_MS)])?[0])
    }

    /// returns the wait before each notch. one wheel event can carry several, with no gap between.
    pub fn scroll(&mut self, notches: usize) -> Result<Vec<f64>, String> {
        let Some(net) = self.networks.get("scroll") else {
            return Ok(heuristic::scroll_waits(&mut self.rng, notches, 0));
        };
        let (mut hidden, mut gap, mut made, mut index) = (None::<Vec<f64>>, 0.0, 0.0, 0.0_f64);
        let mut waits = Vec::with_capacity(notches);
        while waits.len() < notches {
            let inputs = [gap, made, index.min(MAX_BURST_INDEX) / MAX_BURST_INDEX];
            let state = net.step(&inputs, hidden.as_deref());
            let sampled = net.sample(&state, &mut self.rng);
            hidden = Some(state);
            (gap, made) = (sampled[0], sampled[1]);
            let count = (made.abs() * NOTCH_SCALE).round_ties_even().max(1.0) as usize;
            waits.push(if waits.is_empty() {
                0.0
            } else {
                to_ms(gap).min(MAX_NOTCH_GAP_MS)
            });
            waits.resize(waits.len() + count - 1, 0.0);
            index += 1.0;
        }
        waits.truncate(notches);
        Ok(waits)
    }

    /// returns a key beside this one. which key goes wrong is still a guess from the layout,
    /// because the models have not learned it.
    fn neighbor(&mut self, character: char) -> char {
        for row in ROWS {
            let keys: Vec<char> = row.chars().collect();
            if let Some(at) = keys.iter().position(|key| *key == character) {
                let mut near = Vec::new();
                if at > 0 {
                    near.push(keys[at - 1]);
                }
                if at + 1 < keys.len() {
                    near.push(keys[at + 1]);
                }
                let index = self.rng.choose(&vec![1.0; near.len()]);
                return near[index];
            }
        }
        character
    }

    /// returns the strokes of one mistake and its repair, and where typing resumes. the method is
    /// chosen in proportion to how often the user chose it. a repair by clicking counts as arrows,
    /// because typing holds no pointer motion. a word erased in the terminal goes back to the last
    /// space, as readline's ctrl+w does, and elsewhere to the last mark, as ctrl+backspace does.
    fn repair(
        &mut self,
        text: &[char],
        index: usize,
        terminal: bool,
    ) -> Result<(Vec<Stroke>, usize), String> {
        let sampled = self.once("mistakes", &[1.0])?;
        let erased = (sampled[1] * LOG_COUNT_SCALE).exp_m1().round_ties_even() as i64;
        let erased = erased.clamp(1, MAX_ERASED) as usize;
        let run: Vec<char> = text[index + 1..(index + erased).min(text.len())]
            .iter()
            .copied()
            .take_while(char::is_ascii_lowercase)
            .collect();
        let wrong = self.neighbor(text[index]);
        let mut strokes: Vec<Stroke> = std::iter::once(wrong)
            .chain(run.iter().copied())
            .map(|key| Stroke::Key(typed(key)))
            .collect();
        let count = strokes.len();
        strokes.push(Stroke::Notice(to_ms(sampled[0]).min(MAX_NOTICE_MS)));
        let method = if self.repairs.iter().sum::<f64>() > 0.0 {
            let chances = self.repairs;
            self.rng.choose(&chances)
        } else {
            0
        };
        if method == 2 && !run.is_empty() {
            let keys = (0..run.len()).map(|_| "ArrowLeft".to_string());
            let last = ["Backspace".to_string(), typed(text[index]), "End".into()];
            strokes.extend(keys.chain(last).map(Stroke::Key));
            return Ok((strokes, index + 1 + run.len()));
        }
        if method == 1 {
            let in_word = |letter: char| {
                if terminal {
                    !letter.is_whitespace()
                } else {
                    letter.is_alphanumeric()
                }
            };
            let mut start = index;
            while start > 0 && in_word(text[start - 1]) {
                start -= 1;
            }
            strokes.push(Stroke::WordErase);
            return Ok((strokes, start));
        }
        strokes.extend((0..count).map(|_| Stroke::Key("Backspace".to_string())));
        Ok((strokes, index))
    }

    fn with_mistakes(&mut self, text: &[char], terminal: bool) -> Result<Vec<Stroke>, String> {
        let (mut strokes, mut index) = (Vec::new(), 0);
        while index < text.len() {
            let can_err = self.networks.contains_key("mistakes");
            if can_err && text[index].is_lowercase() && self.rng.uniform() < self.mistake_rate {
                let (made, next) = self.repair(text, index, terminal)?;
                strokes.extend(made);
                index = next;
            } else {
                strokes.push(Stroke::Key(typed(text[index])));
                index += 1;
            }
        }
        Ok(strokes)
    }

    /// returns (gap, hold) for one key, from a network that knows it and the key before.
    pub(crate) fn key_step(
        &mut self,
        memory: &mut KeyMemory,
        key: &str,
    ) -> Result<(f64, f64), String> {
        let net = self
            .networks
            .get("keys")
            .ok_or("the file has no keys model")?;
        let embedding = net.embedding.as_ref().ok_or("keys has no embedding")?;
        let token = key_token(key);
        let mut inputs = embedding[memory.previous].clone();
        inputs.extend(&embedding[token]);
        inputs.extend([memory.gap, memory.hold]);
        let state = net.step(&inputs, memory.hidden.as_deref());
        let sampled = net.sample(&state, &mut self.rng);
        memory.hidden = Some(state);
        (memory.gap, memory.hold, memory.previous) = (sampled[0], sampled[1], token);
        Ok((
            to_ms(memory.gap).min(MAX_GAP_MS),
            to_ms(memory.hold).min(MAX_KEY_HOLD_MS),
        ))
    }

    fn key_flow(&mut self, keys: &[String]) -> Result<Vec<(f64, f64)>, String> {
        let mut memory = KeyMemory::default();
        keys.iter()
            .map(|key| self.key_step(&mut memory, key))
            .collect()
    }

    /// returns how long one key is held when it is pressed on its own.
    pub(crate) fn key_hold(&mut self, key: &str) -> Result<f64, String> {
        if self.networks.contains_key("keys") {
            return Ok(self.key_step(&mut KeyMemory::default(), key)?.1);
        }
        let run = heuristic::Run::roll(&mut self.rng, &self.tuning);
        Ok(heuristic::key_hold(&mut self.rng, &self.tuning, &run))
    }

    /// returns a shortcut's wait from its last modifier going down to its key, how long the key is
    /// held, and the wait from the key coming up to the modifiers.
    pub(crate) fn chord_times(
        &mut self,
        modifiers: usize,
        key: &str,
    ) -> Result<(f64, f64, f64), String> {
        if !self.networks.contains_key("chords") {
            let lead = heuristic::lognormal(&mut self.rng, heuristic::CHORD_LEAD);
            let hold = self.key_hold(key)?;
            let lag = heuristic::lognormal(&mut self.rng, heuristic::CHORD_LAG);
            return Ok((lead, hold, lag));
        }
        let limits = [(0, MAX_CHORD_MS), (1, MAX_KEY_HOLD_MS), (2, MAX_CHORD_MS)];
        let times = self.within("chords", &chord_inputs(modifiers, key), &limits)?;
        Ok((times[0], times[1], times[2]))
    }

    /// returns the wait from a pointer intent's last modifier going down to its press, and from
    /// its release to the first modifier coming up.
    pub(crate) fn modifier_times(
        &mut self,
        drag: bool,
        modifiers: usize,
    ) -> Result<(f64, f64), String> {
        if !self.networks.contains_key("modifier_clicks") {
            let lead = heuristic::lognormal(&mut self.rng, heuristic::MODIFIER_LEAD);
            let lag = heuristic::lognormal(&mut self.rng, heuristic::MODIFIER_LAG);
            return Ok((lead, lag));
        }
        let inputs = [
            f64::from(u8::from(drag)),
            modifiers.saturating_sub(1) as f64,
        ];
        let limits = [(0, MAX_MODIFIER_MS), (1, MAX_MODIFIER_MS)];
        let times = self.within("modifier_clicks", &inputs, &limits)?;
        Ok((times[0], times[1]))
    }

    /// returns how long it takes to notice a mistake.
    pub(crate) fn notice_ms(&mut self) -> Result<f64, String> {
        Ok(to_ms(self.once("mistakes", &[1.0])?[0]).min(MAX_NOTICE_MS))
    }

    /// returns timed key events for some text, always ending with exactly that text. holds overlap
    /// the next press, as they do. the terminal erases a word with ctrl+w.
    pub fn typing(&mut self, text: &str, terminal: bool) -> Result<Vec<KeyEvent>, String> {
        let events = if self.networks.contains_key("keys") {
            self.trained_typing(text, terminal)?
        } else {
            heuristic::typing(&mut self.rng, &self.tuning, text)
                .into_iter()
                .map(|(at_ms, down, key)| KeyEvent { at_ms, down, key })
                .collect()
        };
        let composed = self.composed(events)?;
        Ok(self.with_shift(composed))
    }

    /// turns each character the keyboard lacks into the presses the host makes it with, after a
    /// pause to recall them, and moves everything after it later by the time they take.
    fn composed(&mut self, mut events: Vec<KeyEvent>) -> Result<Vec<KeyEvent>, String> {
        events.sort_by(|a, b| a.at_ms.total_cmp(&b.at_ms));
        let (mut out, mut later) = (Vec::new(), 0.0);
        for (index, event) in events.iter().enumerate() {
            if accents::on_keyboard(&event.key) {
                out.push(KeyEvent {
                    at_ms: event.at_ms + later,
                    ..event.clone()
                });
                continue;
            }
            if !event.down {
                continue;
            }
            let hold = events[index + 1..]
                .iter()
                .find(|up| !up.down && up.key == event.key)
                .map_or(0.0, |up| up.at_ms - event.at_ms);
            later += heuristic::lognormal(&mut self.rng, heuristic::RECALL_PAUSE);
            let letter = event.key.chars().next().unwrap_or_default();
            let presses = accents::presses(&self.tuning.accents, letter)
                .unwrap_or_else(|| vec![Press::Key(event.key.clone())]);
            let start = event.at_ms + later;
            later += self.press_all(&mut out, &presses, start, hold)? - start;
        }
        Ok(out)
    }

    /// adds the presses that make one character, starting at `start`, each key held `hold`, and
    /// returns when the last key went down.
    fn press_all(
        &mut self,
        out: &mut Vec<KeyEvent>,
        presses: &[Press],
        start: f64,
        hold: f64,
    ) -> Result<f64, String> {
        let (mut next, mut last) = (start, start);
        let mut add = |at_ms: f64, down: bool, key: &str| {
            out.push(KeyEvent {
                at_ms,
                down,
                key: key.to_string(),
            });
        };
        for press in presses {
            let gap = heuristic::lognormal(&mut self.rng, heuristic::COMPOSE_GAP);
            match press {
                Press::Key(key) => {
                    (last, next) = (next, next + gap);
                    add(last, true, key);
                    add(last + hold, false, key);
                }
                Press::Chord(modifier, key) => {
                    let (lead, held, lag) = self.chord_times(1, key)?;
                    add(next, true, modifier);
                    last = next + lead;
                    add(last, true, key);
                    add(last + held, false, key);
                    add(last + held + lag, false, modifier);
                    next = (last + gap).max(last + held + lag + 1.0);
                }
            }
        }
        Ok(last)
    }

    /// holds shift around the keys that need it. a run of capitals shares one hold, and it never
    /// overlaps a key that must stay unshifted.
    fn with_shift(&mut self, mut events: Vec<KeyEvent>) -> Vec<KeyEvent> {
        events.sort_by(|a, b| a.at_ms.total_cmp(&b.at_ms));
        let downs: Vec<usize> = (0..events.len()).filter(|at| events[*at].down).collect();
        let mut spans: Vec<(f64, f64)> = Vec::new();
        let mut last_plain = f64::NEG_INFINITY;
        for (order, at) in downs.iter().enumerate() {
            let key = events[*at].key.as_str();
            let moment = events[*at].at_ms;
            if !needs_shift(key) {
                last_plain = moment;
                continue;
            }
            let released = events[*at + 1..]
                .iter()
                .find(|event| !event.down && event.key == key)
                .map_or(moment, |event| event.at_ms);
            let lag = SHIFT_LAG.0 + (SHIFT_LAG.1 - SHIFT_LAG.0) * self.rng.uniform();
            let next = downs.get(order + 1).map(|next| events[*next].at_ms);
            let next_plain = next.filter(|_| !needs_shift(&events[downs[order + 1]].key));
            let end = next_plain.map_or(released + lag, |at| (released + lag).min(at - 1.0));
            if let Some(span) = spans
                .last_mut()
                .filter(|span| span.1 >= last_plain.max(moment - SHIFT_JOIN_MS))
            {
                span.1 = end;
                continue;
            }
            let lead = SHIFT_LEAD.0 + (SHIFT_LEAD.1 - SHIFT_LEAD.0) * self.rng.uniform();
            let start = (moment - lead).max(last_plain + 1.0).min(moment - 1.0);
            spans.push((start, end));
        }
        for (start, end) in spans {
            events.push(KeyEvent {
                at_ms: start,
                down: true,
                key: "Shift".to_string(),
            });
            events.push(KeyEvent {
                at_ms: end,
                down: false,
                key: "Shift".to_string(),
            });
        }
        events.sort_by(|a, b| a.at_ms.total_cmp(&b.at_ms));
        events
    }

    fn trained_typing(&mut self, text: &str, terminal: bool) -> Result<Vec<KeyEvent>, String> {
        let chars: Vec<char> = text.chars().collect();
        let strokes = self.with_mistakes(&chars, terminal)?;
        let keys: Vec<String> = strokes
            .iter()
            .filter_map(|stroke| match stroke {
                Stroke::Key(key) => Some(key.clone()),
                Stroke::WordErase => Some("Backspace".to_string()),
                Stroke::Notice(_) => None,
            })
            .collect();
        let mut flow = self.key_flow(&keys)?.into_iter();
        let (mut events, mut now) = (Vec::new(), 0.0);
        let event = |at_ms: f64, down: bool, key: &str| KeyEvent {
            at_ms,
            down,
            key: key.to_string(),
        };
        for stroke in &strokes {
            let key = match stroke {
                Stroke::Notice(ms) => {
                    now += ms;
                    continue;
                }
                Stroke::Key(key) => key.as_str(),
                Stroke::WordErase => {
                    if terminal {
                        "w"
                    } else {
                        "Backspace"
                    }
                }
            };
            let (gap, hold) = flow.next().ok_or("typing ran out of timing")?;
            now += if events.is_empty() { 0.0 } else { gap };
            if matches!(stroke, Stroke::WordErase) {
                let (lead, hold, lag) = self.chord_times(1, key)?;
                events.push(event(now, true, "Control"));
                now += lead;
                events.push(event(now, true, key));
                events.push(event(now + hold, false, key));
                now += hold + lag;
                events.push(event(now, false, "Control"));
            } else {
                events.push(event(now, true, key));
                events.push(event(now + hold, false, key));
            }
        }
        events.sort_by(|a, b| a.at_ms.total_cmp(&b.at_ms));
        Ok(events)
    }
}
