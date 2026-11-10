//! how the host turns counts into pixels. most hosts accelerate a relative mouse, so a fast hand
//! gets more pixels per count than a slow one. the curve starts flat at the configured gain and
//! learns from sightings, each saying how far the reports sent since the last one really went.

use crate::heuristic::Report;

// speeds in counts per ms where the curve is learned. it interpolates on log speed between them
// and stays flat past either end
const SPEEDS: [f64; 9] = [0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 3.2, 6.4, 12.8];
const BINS: usize = SPEEDS.len();
const MIN_WAIT_MS: f64 = 1.0;
// a speed a plan is typically sent at, for the one gain a plan is made with before it is fitted
const PLAN_SPEED: f64 = 1.0;
// each sighting weighs one, whatever its length. evidence fades so the curve can follow the host.
// neighbors are tied, so a speed the hand rarely reaches follows the ones it does, and a faint pull
// to the configured gain keeps it defined
const KEEP: f64 = 0.97;
const SMOOTH: f64 = 0.05;
const PRIOR: f64 = 1e-6;
// a short move says little, since a few pixels of error would swamp it, so below this it weighs
// less, and the shortest teach nothing. short moves are still the ones that show slow speeds
const LEARN_MIN_COUNTS: f64 = 15.0;
const FULL_WEIGHT_COUNTS: f64 = 100.0;
const MIN_GAIN: f64 = 0.05;
const MAX_GAIN: f64 = 20.0;
const FIT_ROUNDS: usize = 8;
const FIT_PX: f64 = 0.5;
const MAX_REPORT_COUNTS: i32 = 127;

#[derive(Clone, Debug)]
pub struct Host {
    base: f64,
    gains: [f64; BINS],
    weight: [[f64; BINS]; BINS],
    sums: [f64; BINS],
}

/// returns the two curve points a speed falls between, and the share of each.
fn basis(speed: f64) -> [(usize, f64); 2] {
    let at = speed.clamp(SPEEDS[0], SPEEDS[BINS - 1]).ln();
    let after = SPEEDS
        .partition_point(|point| point.ln() < at)
        .clamp(1, BINS - 1);
    let (low, high) = (SPEEDS[after - 1].ln(), SPEEDS[after].ln());
    let share = ((at - low) / (high - low)).clamp(0.0, 1.0);
    [(after - 1, 1.0 - share), (after, share)]
}

fn speed(report: &Report) -> f64 {
    f64::from(report.dx).hypot(f64::from(report.dy)) / report.wait_ms.max(MIN_WAIT_MS)
}

pub(crate) fn counts(reports: &[Report]) -> (f64, f64) {
    reports.iter().fold((0.0, 0.0), |sum, report| {
        (sum.0 + f64::from(report.dx), sum.1 + f64::from(report.dy))
    })
}

/// solves a small symmetric system by elimination with partial pivoting.
fn solve(mut a: [[f64; BINS]; BINS], mut b: [f64; BINS]) -> [f64; BINS] {
    for column in 0..BINS {
        let pivot = (column..BINS)
            .max_by(|&i, &j| a[i][column].abs().total_cmp(&a[j][column].abs()))
            .unwrap_or(column);
        a.swap(column, pivot);
        b.swap(column, pivot);
        let top = a[column];
        for row in column + 1..BINS {
            let factor = a[row][column] / top[column];
            for (cell, above) in a[row].iter_mut().zip(top).skip(column) {
                *cell -= factor * above;
            }
            b[row] -= factor * b[column];
        }
    }
    let mut x = [0.0; BINS];
    for row in (0..BINS).rev() {
        let known: f64 = (row + 1..BINS).map(|k| a[row][k] * x[k]).sum();
        x[row] = (b[row] - known) / a[row][row];
    }
    x
}

/// moves each report's share of the path by `shift`, in proportion to the distance covered, and
/// rounds back to whole counts. waits stay, so the plan keeps its timing.
fn reshape(
    reports: &[Report],
    path: &[(f64, f64)],
    shares: &[f64],
    shift: (f64, f64),
) -> Vec<Report> {
    let (mut sent, mut wait, mut out) = ((0, 0), 0.0, Vec::with_capacity(reports.len()));
    for ((report, at), share) in reports.iter().zip(path).zip(shares) {
        wait += report.wait_ms;
        let want = (
            (at.0 + shift.0 * share).round() as i32,
            (at.1 + shift.1 * share).round() as i32,
        );
        let dx = (want.0 - sent.0).clamp(-MAX_REPORT_COUNTS, MAX_REPORT_COUNTS);
        let dy = (want.1 - sent.1).clamp(-MAX_REPORT_COUNTS, MAX_REPORT_COUNTS);
        if dx != 0 || dy != 0 {
            out.push(Report {
                wait_ms: wait,
                dx,
                dy,
            });
            (sent, wait) = ((sent.0 + dx, sent.1 + dy), 0.0);
        }
    }
    out
}

/// gathers reports so each comes at least `report_ms` after the last, as from a device that sends
/// at a fixed rate. a host times reports by when they arrive, so a plan spaced closer than its
/// device can keep would teach the curve at the wrong speeds. counts carry into the next report.
pub fn gather(reports: Vec<Report>, report_ms: f64) -> Vec<Report> {
    if report_ms <= 0.0 {
        return reports;
    }
    let (mut out, mut held) = (Vec::with_capacity(reports.len()), None::<Report>);
    for report in reports {
        let next = match held.take() {
            Some(was)
                if (was.dx + report.dx).abs().max((was.dy + report.dy).abs())
                    <= MAX_REPORT_COUNTS =>
            {
                Report {
                    wait_ms: was.wait_ms + report.wait_ms,
                    dx: was.dx + report.dx,
                    dy: was.dy + report.dy,
                }
            }
            Some(was) => {
                out.push(was);
                report
            }
            None => report,
        };
        if next.wait_ms >= report_ms && (next.dx != 0 || next.dy != 0) {
            out.push(next);
        } else {
            held = Some(next);
        }
    }
    if let Some(last) = held.filter(|last| last.dx != 0 || last.dy != 0) {
        out.push(Report {
            wait_ms: last.wait_ms.max(report_ms),
            ..last
        });
    }
    out
}

impl Host {
    pub fn flat(gain: f64) -> Self {
        Self {
            base: gain,
            gains: [gain; BINS],
            weight: [[0.0; BINS]; BINS],
            sums: [0.0; BINS],
        }
    }

    /// returns pixels per count at a speed in counts per ms.
    pub fn gain_at(&self, speed: f64) -> f64 {
        basis(speed)
            .iter()
            .map(|(bin, share)| self.gains[*bin] * share)
            .sum()
    }

    /// returns the gain a plan is made with before it is fitted to the curve.
    pub fn plan_gain(&self) -> f64 {
        self.gain_at(PLAN_SPEED)
    }

    pub fn curve(&self) -> Vec<(f64, f64)> {
        SPEEDS.iter().copied().zip(self.gains).collect()
    }

    fn is_flat(&self) -> bool {
        self.gains.iter().all(|gain| *gain == self.gains[0])
    }

    /// returns how far each report should move the pointer, in pixels.
    pub fn motion(&self, reports: &[Report]) -> Vec<(f64, f64)> {
        reports
            .iter()
            .map(|report| {
                let gain = self.gain_at(speed(report));
                (f64::from(report.dx) * gain, f64::from(report.dy) * gain)
            })
            .collect()
    }

    pub fn image(&self, reports: &[Report]) -> (f64, f64) {
        self.motion(reports)
            .iter()
            .fold((0.0, 0.0), |sum, step| (sum.0 + step.0, sum.1 + step.1))
    }

    /// learns from reports whose motion on screen was seen. each axis is one equation in the gains
    /// at the speeds the reports went, scaled by the path's length so a sighting weighs `weight`,
    /// and the curve is the least squares answer over all the evidence so far. a move too short or
    /// a gain no host has teaches nothing.
    pub fn learn(&mut self, reports: &[Report], moved: (f64, f64), weight: f64) {
        let sent = counts(reports);
        let distance = sent.0.hypot(sent.1);
        let ratio = moved.0.hypot(moved.1) / distance.max(f64::EPSILON);
        if distance < LEARN_MIN_COUNTS || !(MIN_GAIN..=MAX_GAIN).contains(&ratio) {
            return;
        }
        let length: f64 = reports
            .iter()
            .map(|report| f64::from(report.dx).hypot(f64::from(report.dy)))
            .sum::<f64>()
            / (weight * (distance / FULL_WEIGHT_COUNTS).min(1.0)).sqrt();
        let (mut along_x, mut along_y) = ([0.0; BINS], [0.0; BINS]);
        for report in reports {
            for (bin, share) in basis(speed(report)) {
                along_x[bin] += f64::from(report.dx) * share / length;
                along_y[bin] += f64::from(report.dy) * share / length;
            }
        }
        let seen = (moved.0 / length, moved.1 / length);
        for i in 0..BINS {
            for j in 0..BINS {
                self.weight[i][j] =
                    KEEP * self.weight[i][j] + along_x[i] * along_x[j] + along_y[i] * along_y[j];
            }
            self.sums[i] = KEEP * self.sums[i] + along_x[i] * seen.0 + along_y[i] * seen.1;
        }
        self.gains = self.solve().map(|gain| gain.clamp(MIN_GAIN, MAX_GAIN));
    }

    fn solve(&self) -> [f64; BINS] {
        let (mut a, mut b) = (self.weight, self.sums);
        for i in 0..BINS {
            a[i][i] += PRIOR;
            b[i] += PRIOR * self.base;
            for j in [i.wrapping_sub(1), i + 1] {
                if j < BINS {
                    a[i][i] += SMOOTH;
                    a[i][j] -= SMOOTH;
                }
            }
        }
        solve(a, b)
    }

    /// stretches a plan made at the plan gain so the curve carries it `want` pixels. the hand's
    /// counts keep their shape and timing, as a person used to a host moves the same way only
    /// farther or shorter. a flat curve needs nothing.
    pub fn fit(&self, reports: Vec<Report>, want: (f64, f64)) -> Vec<Report> {
        if self.is_flat() || reports.is_empty() {
            return reports;
        }
        let (mut path, mut at) = (Vec::with_capacity(reports.len()), (0.0, 0.0));
        let (mut covered, mut lengths) = (0.0, Vec::with_capacity(reports.len()));
        for report in &reports {
            at = (at.0 + f64::from(report.dx), at.1 + f64::from(report.dy));
            covered += f64::from(report.dx).hypot(f64::from(report.dy));
            path.push(at);
            lengths.push(covered);
        }
        let shares: Vec<f64> = lengths
            .iter()
            .map(|length| length / covered.max(f64::EPSILON))
            .collect();
        let (mut aim, mut previous) = (at, None::<((f64, f64), (f64, f64))>);
        let mut best = (f64::INFINITY, reports.clone());
        for _ in 0..FIT_ROUNDS {
            let candidate = reshape(&reports, &path, &shares, (aim.0 - at.0, aim.1 - at.1));
            let image = self.image(&candidate);
            let miss = (want.0 - image.0, want.1 - image.1);
            let size = miss.0.hypot(miss.1);
            if size < best.0 {
                best = (size, candidate);
            }
            if size < FIT_PX {
                break;
            }
            // pixels per count added, from the last two tries once there are two, because a faster
            // plan also gets more pixels from each count
            let slope = match previous {
                Some((was, seen)) if (aim.0 - was.0).hypot(aim.1 - was.1) > FIT_PX => {
                    (image.0 - seen.0).hypot(image.1 - seen.1)
                        / (aim.0 - was.0).hypot(aim.1 - was.1)
                }
                _ => image.0.hypot(image.1) / aim.0.hypot(aim.1).max(1.0),
            }
            .clamp(MIN_GAIN, MAX_GAIN);
            previous = Some((aim, image));
            aim = (aim.0 + miss.0 / slope, aim.1 + miss.1 / slope);
        }
        best.1
    }
}
