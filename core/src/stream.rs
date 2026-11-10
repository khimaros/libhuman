//! typing that arrives one keyboard report at a time, as it does in a device that forwards what a
//! host is sent. nothing about the coming text is known, so a mistake is a key beside this one, or
//! this one twice, erased at once. a report is HID boot layout: modifiers, a reserved byte, then
//! up to six keys held.

use crate::behaviors::KeyMemory;
use crate::heuristic::{self, Run};
use crate::model::Model;

const MODIFIERS: usize = 0;
const KEYS_AT: usize = 2;
const SHIFT_MASK: u8 = 0x22;
const USAGE_A: u8 = 0x04;
const USAGE_Z: u8 = 0x1d;
const USAGE_1: u8 = 0x1e;
const USAGE_ENTER: u8 = 0x28;
const USAGE_BACKSPACE: u8 = 0x2a;
const USAGE_SLASH: u8 = 0x38;
// the characters of usages 1 through slash on a US layout, unshifted and shifted
const PLAIN: &str = "1234567890\n\u{1b}\u{8}\t -=[]\\#;'`,./";
const SHIFTED: &str = "!@#$%^&*()\n\u{1b}\u{8}\t _+{}|~:\"~<>?";
// a quiet spell this long ends a run, and the next press starts a new one
const RUN_QUIET_MS: f64 = 1000.0;

/// what typing remembers between reports. its clock only counts time the caller says went by.
#[derive(Clone, Debug, Default)]
pub(crate) struct KeyStream {
    now: f64,
    held: Vec<u8>,
    planned: Vec<u8>,
    last_press: Option<f64>,
    last_plan: Option<f64>,
    pause: f64,
    hold: f64,
    run: i64,
    character: Run,
    doubled: Option<Vec<u8>>,
    memory: KeyMemory,
}

/// one report to send, and whether it is the erase that follows noticing a mistake.
struct Step {
    report: Vec<u8>,
    notice: bool,
}

impl Step {
    fn plain(report: &[u8]) -> Self {
        Self {
            report: report.to_vec(),
            notice: false,
        }
    }
}

fn first_new(keys: &[u8], held: &[u8]) -> Option<u8> {
    keys.iter()
        .copied()
        .find(|key| *key != 0 && !held.contains(key))
}

/// returns the name a key has in typing, such as "a", "A", "!", or "Backspace".
fn key_name(modifiers: u8, usage: u8) -> Option<String> {
    let shifted = modifiers & SHIFT_MASK != 0;
    match usage {
        USAGE_A..=USAGE_Z => {
            let letter = char::from(b'a' + usage - USAGE_A);
            Some(
                if shifted {
                    letter.to_ascii_uppercase()
                } else {
                    letter
                }
                .to_string(),
            )
        }
        USAGE_ENTER => Some("Enter".into()),
        USAGE_BACKSPACE => Some("Backspace".into()),
        USAGE_1..=USAGE_SLASH => {
            let table = if shifted { SHIFTED } else { PLAIN };
            table
                .chars()
                .nth(usize::from(usage - USAGE_1))
                .map(String::from)
        }
        _ => None,
    }
}

fn pause_after(name: Option<&str>) -> f64 {
    match name {
        Some("Enter") => heuristic::pause_after('\n'),
        Some(name) if name.chars().count() == 1 => {
            heuristic::pause_after(name.chars().next().unwrap_or(' '))
        }
        _ => 1.0,
    }
}

/// returns the press and release of backspace. it goes out unshifted, because some applications
/// treat shift+backspace as something else.
fn erase(size: usize) -> [Step; 2] {
    let mut press = vec![0; size];
    press[KEYS_AT] = USAGE_BACKSPACE;
    let release = Step::plain(&vec![0; size]);
    [
        Step {
            report: press,
            notice: true,
        },
        release,
    ]
}

/// keeps mistakes to text: a mistyped shortcut or command key would run the wrong action, and
/// backspace could not undo it.
fn may_mistype(report: &[u8], pressed: u8, stream: &KeyStream) -> bool {
    (USAGE_A..=USAGE_Z).contains(&pressed)
        && stream.run >= stream.character.min_run
        && report[MODIFIERS] & !SHIFT_MASK == 0
        && report[KEYS_AT..].iter().filter(|key| **key != 0).count() == 1
}

impl Model {
    /// takes one keyboard report as it arrives and returns (wait_ms, report) steps to send.
    /// `idle_ms` is the time since the last step went out, which counts toward the next wait. live
    /// input passes through as is, so the stream knows what is held when typing is paced again.
    pub fn key_report(
        &mut self,
        report: &[u8],
        idle_ms: f64,
        live: bool,
    ) -> Result<Vec<(f64, Vec<u8>)>, String> {
        if report.len() <= KEYS_AT {
            return Err("a keyboard report needs modifiers and keys".into());
        }
        let mut stream = std::mem::take(&mut self.stream);
        stream.now += idle_ms.max(0.0);
        let answer = if live {
            stream.planned = report[KEYS_AT..].to_vec();
            stream.held.clone_from(&stream.planned);
            Ok(vec![(0.0, report.to_vec())])
        } else {
            let steps = self.plan_keys(&mut stream, report);
            steps
                .into_iter()
                .map(|step| Ok((self.pace(&mut stream, &step)?, step.report)))
                .collect()
        };
        self.stream = stream;
        answer
    }

    fn new_run(&mut self, stream: &mut KeyStream) {
        stream.run = 1;
        stream.character = Run::roll(&mut self.rng, &self.tuning);
        stream.memory = KeyMemory::default();
        stream.pause = 1.0;
    }

    fn typo_odds(&self, stream: &KeyStream) -> f64 {
        match (
            self.networks.contains_key("keys"),
            self.networks.contains_key("mistakes"),
        ) {
            (false, _) => stream.character.typo,
            (true, true) => self.mistake_rate,
            (true, false) => 0.0,
        }
    }

    /// decides whether this report carries a mistake. a nearby key goes in ahead of the real press,
    /// and a doubled letter follows the real release, because that is the order they happen in.
    fn plan_keys(&mut self, stream: &mut KeyStream, report: &[u8]) -> Vec<Step> {
        let keys = &report[KEYS_AT..];
        let mut steps = vec![Step::plain(report)];
        if let Some(pressed) = first_new(keys, &stream.planned) {
            stream.doubled = None;
            if stream
                .last_plan
                .is_some_and(|at| stream.now - at <= RUN_QUIET_MS)
            {
                stream.run += 1;
            } else {
                self.new_run(stream);
            }
            stream.last_plan = Some(stream.now);
            if may_mistype(report, pressed, stream) && self.rng.uniform() < self.typo_odds(stream) {
                if self.rng.uniform() < stream.character.double {
                    stream.doubled = Some(report.to_vec());
                } else {
                    steps.splice(0..0, self.nearby_mistake(report, pressed));
                }
            }
        } else if keys.iter().all(|key| *key == 0)
            && let Some(doubled) = stream.doubled.take()
        {
            steps.push(Step::plain(&doubled));
            steps.push(Step::plain(report));
            steps.extend(erase(report.len()));
        }
        stream.planned = keys.to_vec();
        steps
    }

    /// types the letter beside the intended one, lets it go, and erases it.
    fn nearby_mistake(&mut self, report: &[u8], intended: u8) -> Vec<Step> {
        let letter = char::from(b'a' + intended - USAGE_A);
        let Some(wrong) = heuristic::neighbor(&mut self.rng, letter) else {
            return Vec::new();
        };
        let mut typo = report.to_vec();
        for key in &mut typo[KEYS_AT..] {
            if *key == intended {
                *key = wrong as u8 - b'a' + USAGE_A;
            }
        }
        let mut lifted = vec![0; report.len()];
        lifted[MODIFIERS] = report[MODIFIERS];
        let mut steps = vec![Step::plain(&typo), Step::plain(&lifted)];
        steps.extend(erase(report.len()));
        steps
    }

    /// returns the wait before a step: a press keeps to its gap after the last press, and a
    /// release to its hold. time already spent counts toward both.
    fn pace(&mut self, stream: &mut KeyStream, step: &Step) -> Result<f64, String> {
        let keys = &step.report[KEYS_AT..];
        let pressed = first_new(keys, &stream.held);
        let deadline = if let Some(usage) = pressed {
            let (gap, hold) = self.key_timing(stream, step, usage)?;
            stream.hold = hold;
            stream.last_press.map(|at| at + gap)
        } else if first_new(&stream.held, keys).is_some() {
            stream.last_press.map(|at| at + stream.hold)
        } else {
            None
        };
        let wait = deadline.map_or(0.0, |at| (at - stream.now).max(0.0));
        stream.now += wait;
        if pressed.is_some() {
            stream.last_press = Some(stream.now);
        }
        stream.held = keys.to_vec();
        Ok(wait)
    }

    /// returns (gap, hold) for a press, from the keys network when there is one.
    fn key_timing(
        &mut self,
        stream: &mut KeyStream,
        step: &Step,
        usage: u8,
    ) -> Result<(f64, f64), String> {
        let name = key_name(step.report[MODIFIERS], usage);
        if self.networks.contains_key("keys") {
            let (gap, hold) = self.key_step(&mut stream.memory, name.as_deref().unwrap_or(""))?;
            let notice = match (step.notice, self.networks.contains_key("mistakes")) {
                (false, _) => 0.0,
                (true, true) => self.notice_ms()?,
                (true, false) => gap * heuristic::notice_pause(&mut self.rng, &self.tuning),
            };
            return Ok((gap + notice, hold));
        }
        if step.notice {
            stream.pause = heuristic::notice_pause(&mut self.rng, &self.tuning);
        }
        let gap = heuristic::key_gap(&mut self.rng, &self.tuning, &stream.character, stream.pause);
        let after = pause_after(name.as_deref());
        stream.pause = heuristic::varied(&mut self.rng, after, self.tuning.variance);
        let hold = heuristic::key_hold(&mut self.rng, &self.tuning, &stream.character);
        Ok((gap, hold))
    }
}
