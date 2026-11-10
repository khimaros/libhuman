//! a host's own gestures through the hand, at screen pixels with no page, on an output that keeps
//! a pointer as a display does.

use human::{Action, Intent, Model, Pace, Target};
use human_cdp::{Cue, Frame, Hand, Output, Page, Stop};
use serde_json::Value;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const SCREEN: (f64, f64) = (1280.0, 800.0);
const BUTTON: Target = Target {
    x: 640.0,
    y: 400.0,
    width: 80.0,
    height: 30.0,
};
const FAR: Target = Target {
    x: 1100.0,
    y: 700.0,
    width: 20.0,
    height: 20.0,
};
const MOVED_TO: (f64, f64) = (5.0, 5.0);
const TAKEN_AFTER: usize = 5;
const SEED: u64 = 7;
const CUE_AFTER: Duration = Duration::from_millis(1500);
const CAP_MS: f64 = 10000.0;
const SHORT_CAP_MS: f64 = 1200.0;
const CAP_SLACK_MS: f64 = 100.0;
// the user let go of a hold no sooner than 283 ms after its cue turned green
const MIN_CUE_REACTION: Duration = Duration::from_millis(280);

/// a screen that records what it was sent and keeps the pointer where the last move put it, or
/// somewhere else once a person takes it.
struct Screen {
    log: Arc<Mutex<Vec<Action>>>,
    at: (f64, f64),
    played: usize,
    taken_after: Option<usize>,
    person: Arc<AtomicBool>,
    up_at: Arc<Mutex<Option<Instant>>>,
}

impl Output for Screen {
    fn frame(&mut self, page: Option<&Page>) -> Result<Frame, String> {
        assert!(page.is_none(), "a host gesture has no page");
        Ok(Frame {
            left: 0.0,
            top: 0.0,
            width: SCREEN.0,
            height: SCREEN.1,
        })
    }

    fn play(
        &mut self,
        _page: Option<&Page>,
        action: &Action,
        _at: (f64, f64),
        _wait: bool,
    ) -> Result<(), String> {
        match action {
            Action::Move { x, y, .. } => self.at = (*x, *y),
            Action::Up { .. } => *self.up_at.lock().unwrap() = Some(Instant::now()),
            _ => {}
        }
        self.played += 1;
        self.log.lock().unwrap().push(action.clone());
        Ok(())
    }

    fn pointer(&mut self, _page: Option<&Page>) -> Option<(f64, f64)> {
        match self.taken_after {
            Some(after) if self.played >= after => Some(MOVED_TO),
            _ => Some(self.at),
        }
    }

    fn taken_over(&mut self) -> bool {
        self.person.load(Ordering::Relaxed)
    }
}

/// a hand on a screen, with what the screen saw: its actions, when the button last went up, and
/// whether its host says a person has acted at it.
struct Rig {
    hand: Hand,
    log: Arc<Mutex<Vec<Action>>>,
    person: Arc<AtomicBool>,
    up_at: Arc<Mutex<Option<Instant>>>,
}

fn hand(taken_after: Option<usize>) -> (Hand, Arc<Mutex<Vec<Action>>>) {
    let rig = rig(taken_after);
    (rig.hand, rig.log)
}

fn rig(taken_after: Option<usize>) -> Rig {
    let (log, person, up_at) = (Arc::default(), Arc::default(), Arc::default());
    let screen = Screen {
        log: Arc::clone(&log),
        at: (200.0, 200.0),
        played: 0,
        taken_after,
        person: Arc::clone(&person),
        up_at: Arc::clone(&up_at),
    };
    let model = Arc::new(Mutex::new(Model::heuristic(&Value::Null, SEED)));
    let hand = Hand::start(model, Box::new(screen));
    Rig {
        hand,
        log,
        person,
        up_at,
    }
}

/// returns a cue that shows `after` from its first asking, and a note of when it first said so.
fn cue_after(after: Duration) -> (Cue, Arc<Mutex<Option<Instant>>>) {
    let shown = Arc::new(Mutex::new(None));
    let noted = Arc::clone(&shown);
    let mut start = None;
    let cue: Cue = Box::new(move || {
        let start = *start.get_or_insert_with(Instant::now);
        let showing = start.elapsed() >= after;
        let mut noted = noted.lock().unwrap();
        if showing && noted.is_none() {
            *noted = Some(Instant::now());
        }
        Ok(showing)
    });
    (cue, shown)
}

#[test]
fn a_host_hold_lets_go_a_reaction_after_its_cue() {
    let rig = rig(None);
    let (cue, shown) = cue_after(CUE_AFTER);
    let hold = rig
        .hand
        .hold_until(BUTTON, cue, CAP_MS)
        .expect("the hold plays");
    assert!(hold.cued);
    let shown = shown.lock().unwrap().expect("the cue showed");
    let up = rig.up_at.lock().unwrap().expect("the button went up");
    assert!(
        up.duration_since(shown) >= MIN_CUE_REACTION,
        "{:?}",
        up - shown
    );
    let log = rig.log.lock().unwrap();
    let downs = log
        .iter()
        .filter(|action| matches!(action, Action::Down { .. }));
    assert_eq!(downs.count(), 1);
}

#[test]
fn a_host_hold_whose_cue_never_comes_lets_go_at_its_cap_and_says_so() {
    let rig = rig(None);
    let (cue, _) = cue_after(Duration::from_secs(3600));
    let hold = rig
        .hand
        .hold_until(BUTTON, cue, SHORT_CAP_MS)
        .expect("the hold plays");
    assert!(!hold.cued);
    assert!(
        (hold.held_ms - SHORT_CAP_MS).abs() < CAP_SLACK_MS,
        "{}",
        hold.held_ms
    );
    assert!(rig.up_at.lock().unwrap().is_some());
}

#[test]
fn a_host_intent_a_person_acts_on_before_its_first_event_plays_nothing() {
    let Rig {
        hand, log, person, ..
    } = rig(None);
    person.store(true, Ordering::Relaxed);
    let typing = Intent::Type {
        text: "Hi".into(),
        terminal: false,
        mistakes: false,
    };
    assert_eq!(
        hand.act(typing, Pace::default()),
        Err(Stop::TakenOver { sent: 0 })
    );
    assert!(log.lock().unwrap().is_empty());
}

#[test]
fn a_host_click_plays_at_screen_pixels_and_says_how_much_went_out() {
    let (hand, log) = hand(None);
    let click = Intent::Click {
        target: BUTTON,
        button: 0,
        clicks: 1,
        keys: Vec::new(),
    };
    let played = hand.act(click, Pace::default()).expect("the click plays");
    let log = log.lock().unwrap();
    assert_eq!(played.events, log.len());
    let down = log
        .iter()
        .position(|action| matches!(action, Action::Down { .. }));
    let up = log
        .iter()
        .position(|action| matches!(action, Action::Up { .. }));
    assert!(down.is_some() && up > down);
    let pressed = log[..down.unwrap()]
        .iter()
        .rev()
        .find_map(|action| match action {
            Action::Move { x, y, .. } => Some((*x, *y)),
            _ => None,
        });
    let (x, y) = pressed.expect("the hand reached before pressing");
    assert!(
        (x - BUTTON.x).abs() <= BUTTON.width / 2.0 && (y - BUTTON.y).abs() <= BUTTON.height / 2.0
    );
}

#[test]
fn a_host_reach_a_person_takes_over_stops_and_says_so() {
    let (hand, _) = hand(Some(TAKEN_AFTER));
    let reach = Intent::Move {
        target: FAR,
        keys: Vec::new(),
    };
    match hand.act(reach, Pace::default()) {
        Err(Stop::TakenOver { sent }) => assert_eq!(sent, TAKEN_AFTER),
        other => panic!("expected a takeover, got {other:?}"),
    }
}

#[test]
fn host_typing_holds_shift_for_a_capital() {
    let (hand, log) = hand(None);
    let typing = Intent::Type {
        text: "Hi".into(),
        terminal: false,
        mistakes: false,
    };
    hand.act(typing, Pace::default())
        .expect("the text is typed");
    let log = log.lock().unwrap();
    assert!(
        log.iter()
            .any(|action| *action == Action::KeyDown("Shift".into()))
    );
}
