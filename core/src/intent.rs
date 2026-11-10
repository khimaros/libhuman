//! whole primitives. a caller starts an intent, plays the chunks of events it hands back, and may
//! report what it saw between them. a person glances while acting, so a chunk ends where they
//! would, and what the caller saw there decides what comes next: a fix, a new reach, or giving up.
//! a caller that never looks still gets the whole primitive, played on the model's own tracking.

use crate::behaviors::{KeyEvent, drift_reports};
use crate::heuristic::{self, Report};
use crate::model::Model;

// a drag grips its target no further down than this from its top edge, as a title bar is taken
const DRAG_GRIP_PX: f64 = 20.0;
// a drop with no area of its own is aimed at as a target this size
const DROP_PX: f64 = 16.0;
// a target that shifted less than this is still where it was
const MOVED_PX: f64 = 2.0;
// after this many looks the hand stops fixing and presses, and gives up a target still moving
const MAX_LOOKS: usize = 10;
// a lost pointer is nudged this many times, as a resting hand nudges it but at once, before the
// search is given up
const MAX_FINDS: usize = 6;
// a search first strokes this far toward the middle on each axis, more than a pointer's size, so
// one hidden at an edge comes clear of it
const INWARD_PX: f64 = 40.0;
// no recorded rest ran past 19 s after the mouse was last used, so nothing says a hand still nudges
// after this. longer waits in drill-wait would show whether it leaves the mouse
const LONGEST_REST_MS: f64 = 20000.0;

/// a target on screen: its middle and its size, in pixels.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Target {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

impl Target {
    fn middle(&self) -> (f64, f64) {
        (self.x, self.y)
    }

    fn size(&self) -> (f64, f64) {
        (self.width, self.height)
    }

    fn shifted(&self, other: &Self) -> bool {
        (self.x - other.x).hypot(self.y - other.y) > MOVED_PX
            || (self.width - other.width).abs() > MOVED_PX
            || (self.height - other.height).abs() > MOVED_PX
    }
}

/// what a caller wants done. buttons are 0 left, 1 middle, and 2 right, and positive notches
/// scroll down. a chord taps its last key while holding the rest. a pointer intent's keys are
/// modifiers held through it, as for a ctrl+click or a super+drag. `Held` is the hand while the
/// caller keeps the last press down for as long as it likes, a slice at a time.
#[derive(Clone, Debug, PartialEq)]
pub enum Intent {
    Move {
        target: Target,
        keys: Vec<String>,
    },
    Click {
        target: Target,
        button: usize,
        clicks: u32,
        keys: Vec<String>,
    },
    Drag {
        target: Target,
        to: (f64, f64),
        drop: (f64, f64),
        keys: Vec<String>,
    },
    Hold {
        target: Target,
        ms: f64,
        keys: Vec<String>,
    },
    Wheel {
        notches: i32,
        pane: Option<Target>,
    },
    Type {
        text: String,
        terminal: bool,
        mistakes: bool,
    },
    HoldKey {
        key: String,
        ms: f64,
    },
    Chord {
        keys: Vec<String>,
    },
    Rest {
        ms: f64,
        since_key_ms: Option<f64>,
        since_mouse_ms: Option<f64>,
    },
    ReadWords {
        passage: [f64; 4],
        lines: f64,
        words: f64,
    },
    FindPointer,
    Held {
        ms: f64,
    },
}

/// what a caller knows about the time before an intent: how long since its last chunk finished,
/// counting any thinking, whether a new step of the task began, and how much just appeared. with
/// no idle time the caller keeps its own pace, and nothing is waited.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Pace {
    pub idle_ms: Option<f64>,
    pub new_step: bool,
    pub shown: f64,
}

impl Intent {
    /// returns the kind of action the user's pauses were measured between, or nothing for a hand
    /// that only waits.
    fn kind(&self) -> Option<&'static str> {
        match self {
            Self::Wheel { .. } => Some("wheel"),
            Self::Type { .. } | Self::HoldKey { .. } | Self::Chord { .. } => Some("key"),
            Self::Rest { .. } | Self::ReadWords { .. } | Self::Held { .. } => None,
            _ => Some("mouse"),
        }
    }

    fn target(&self) -> Option<Target> {
        match self {
            Self::Move { target, .. }
            | Self::Click { target, .. }
            | Self::Drag { target, .. }
            | Self::Hold { target, .. } => Some(*target),
            _ => None,
        }
    }

    fn keys(&self) -> &[String] {
        match self {
            Self::Move { keys, .. }
            | Self::Click { keys, .. }
            | Self::Drag { keys, .. }
            | Self::Hold { keys, .. } => keys,
            _ => &[],
        }
    }
}

/// a key or button the device is holding down.
#[derive(Clone, Debug, PartialEq)]
enum Held {
    Key(String),
    Button(usize),
}

/// returns what is held after some events, given what was held before them.
fn holding(before: &[Held], events: &[Event]) -> Vec<Held> {
    let mut held = before.to_vec();
    let drop = |item: Held, held: &mut Vec<Held>| {
        if let Some(at) = held.iter().rposition(|other| *other == item) {
            held.remove(at);
        }
    };
    for event in events {
        match &event.action {
            Action::KeyDown(key) => held.push(Held::Key(key.clone())),
            Action::Down { button, .. } => held.push(Held::Button(*button)),
            Action::KeyUp(key) => drop(Held::Key(key.clone()), &mut held),
            Action::Up { button, .. } => drop(Held::Button(*button), &mut held),
            _ => {}
        }
    }
    held
}

/// something the caller saw. the target is the drop area once a drag is carrying. a person
/// taking the mouse says how many events of the last chunk went out first.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Fact {
    Pointer(f64, f64),
    Target(Option<Target>),
    OnTarget(bool),
    TakenOver(usize),
}

/// one thing to do. a move is in whole counts, with the absolute pixels the pointer is at after it.
#[derive(Clone, Debug, PartialEq)]
pub enum Action {
    Move { dx: i32, dy: i32, x: f64, y: f64 },
    Down { button: usize, count: u32 },
    Up { button: usize, count: u32 },
    Wheel { notches: i32 },
    KeyDown(String),
    KeyUp(String),
    Wait,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Event {
    pub wait_ms: f64,
    pub action: Action,
}

impl Event {
    fn point(&self) -> Option<(f64, f64)> {
        match self.action {
            Action::Move { x, y, .. } => Some((x, y)),
            _ => None,
        }
    }

    fn counts(&self) -> Option<(f64, f64)> {
        match self.action {
            Action::Move { dx, dy, .. } => Some((f64::from(dx), f64::from(dy))),
            _ => None,
        }
    }
}

/// how a chunk ends: where a person would look, with the intent finished, or given up.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Then {
    Glance,
    Done,
    Lost,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Chunk {
    pub events: Vec<Event>,
    pub then: Then,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Stage {
    Reach,
    Carry,
    Find,
}

/// a pointer intent under way: where it aims, how often it looked, and for a drag, the waits
/// before and after letting go. with keys held, the stillness before the press is drawn with the
/// reach, so the keys go down in time for it, and `lag` is how long they stay after the release.
struct Active {
    intent: Intent,
    stage: Stage,
    target: Target,
    aim: (f64, f64),
    looks: usize,
    release: (f64, f64),
    settle: Option<f64>,
    lag: f64,
}

impl Active {
    /// returns the part of the target a hand aims into: the top of a dragged one, and at least a
    /// small area around a drop point.
    fn region(&self) -> Target {
        let target = self.target;
        match (&self.intent, self.stage) {
            (_, Stage::Carry) => Target {
                width: target.width.max(DROP_PX),
                height: target.height.max(DROP_PX),
                ..target
            },
            (Intent::Drag { .. }, Stage::Reach) => {
                let height = target.height.min(DRAG_GRIP_PX);
                let y = target.y - target.height / 2.0 + height / 2.0;
                Target {
                    y,
                    height,
                    ..target
                }
            }
            _ => target,
        }
    }
}

/// the last chunk handed out, so a takeover can say how much of it went out, and what was held
/// before it.
struct Handed {
    from: (f64, f64),
    events: Vec<Event>,
    held: Vec<Held>,
}

#[derive(Default)]
pub(crate) struct Intents {
    active: Option<Active>,
    facts: Vec<Fact>,
    last: Option<Handed>,
    last_kind: Option<&'static str>,
    /// how long the hand has rested since the last intent that moved the mouse.
    rested_ms: f64,
    /// what the device holds down after the chunks handed out so far.
    held: Vec<Held>,
    /// whether a takeover left something held, for `next` to let go of.
    releasing: bool,
    /// where the last press handed out went down, which a caller holding it open wavers near.
    pressed_at: Option<(f64, f64)>,
}

/// events on one clock, each waiting since the one before.
#[derive(Default)]
struct Line {
    events: Vec<Event>,
    pending: f64,
}

impl Line {
    fn wait(&mut self, ms: f64) {
        self.pending += ms.max(0.0);
    }

    fn push(&mut self, action: Action) {
        self.events.push(Event {
            wait_ms: self.pending,
            action,
        });
        self.pending = 0.0;
    }

    fn end(mut self, then: Then) -> Chunk {
        if self.pending > 0.0 {
            self.push(Action::Wait);
        }
        Chunk {
            events: self.events,
            then,
        }
    }

    /// returns how long the line runs, its trailing wait included.
    fn length(&self) -> f64 {
        self.events.iter().map(|event| event.wait_ms).sum::<f64>() + self.pending
    }

    /// returns when the last event matching `wanted` happens, or the start.
    fn last_time(&self, wanted: fn(&Action) -> bool) -> f64 {
        let (mut at, mut found) = (0.0, 0.0);
        for event in &self.events {
            at += event.wait_ms;
            if wanted(&event.action) {
                found = at;
            }
        }
        found
    }

    /// starts everything `ms` later.
    fn later(&mut self, ms: f64) {
        match self.events.first_mut() {
            Some(first) => first.wait_ms += ms,
            None => self.pending += ms,
        }
    }

    /// puts an action `at` ms from the start, among the events already there, or after them all
    /// once the trailing wait is spent.
    fn insert(&mut self, at: f64, action: Action) {
        let mut before = 0.0;
        for index in 0..self.events.len() {
            let wait = self.events[index].wait_ms;
            if before + wait > at {
                let wait_ms = (at - before).max(0.0);
                self.events[index].wait_ms -= wait_ms;
                self.events.insert(index, Event { wait_ms, action });
                return;
            }
            before += wait;
        }
        let wait_ms = (at - before).max(0.0);
        self.events.push(Event { wait_ms, action });
        self.pending = (self.pending - wait_ms).max(0.0);
    }
}

fn inside(at: (f64, f64), target: &Target) -> bool {
    (at.0 - target.x).abs() <= target.width / 2.0 && (at.1 - target.y).abs() <= target.height / 2.0
}

/// returns a chunk that waits `ms` more before its first event.
fn delayed(mut chunk: Chunk, ms: f64) -> Chunk {
    match chunk.events.first_mut() {
        _ if ms <= 0.0 => {}
        Some(first) => first.wait_ms += ms,
        None => chunk.events.push(Event {
            wait_ms: ms,
            action: Action::Wait,
        }),
    }
    chunk
}

enum Look {
    Fine,
    Again,
    Lost,
}

fn key_line(events: Vec<KeyEvent>) -> Line {
    let (mut line, mut now) = (Line::default(), 0.0);
    for event in events {
        line.wait(event.at_ms - now);
        now = now.max(event.at_ms);
        line.push(if event.down {
            Action::KeyDown(event.key)
        } else {
            Action::KeyUp(event.key)
        });
    }
    line
}

impl Model {
    /// starts an intent, dropping any under way, and returns its first chunk, which first waits
    /// what is left of the user's pause between the last kind of action and this one.
    pub fn begin(&mut self, intent: Intent, pace: Pace) -> Result<Chunk, String> {
        self.intents.active = None;
        self.intents.facts.clear();
        self.intents.releasing = false;
        if intent.kind() != Some("key") {
            self.enter();
        }
        let from = self.position();
        let freed = self.let_go_all();
        let wait = self.paced(&intent, pace)?;
        let chunk = match &intent {
            Intent::Wheel { notches, pane } => self.wheel(*notches, *pane)?.end(Then::Done),
            Intent::Type {
                text,
                terminal,
                mistakes,
            } => self.type_text(text, *terminal, *mistakes)?.end(Then::Done),
            Intent::HoldKey { key, ms } => self.hold_key(key, *ms)?.end(Then::Done),
            Intent::Chord { keys } => self.chord(keys)?.end(Then::Done),
            Intent::Rest {
                ms,
                since_key_ms,
                since_mouse_ms,
            } => {
                let on_keys = self.on_keys(*since_key_ms, *since_mouse_ms);
                let rested = since_mouse_ms.unwrap_or(self.intents.rested_ms);
                self.intents.rested_ms = rested + ms;
                self.rest(*ms, on_keys, rested).end(Then::Done)
            }
            Intent::ReadWords {
                passage,
                lines,
                words,
            } => self.read_words(*passage, *lines, *words)?.end(Then::Done),
            Intent::FindPointer => self.start_find(),
            Intent::Held { ms } => {
                let home = self.intents.pressed_at.unwrap_or(from);
                let mut line = Line::default();
                self.waver_for(&mut line, *ms, home);
                line.end(Then::Done)
            }
            _ => self.approach(intent.clone())?,
        };
        if let Some(kind) = intent.kind() {
            self.intents.last_kind = Some(kind);
        }
        if matches!(intent.kind(), Some("mouse" | "wheel")) {
            self.intents.rested_ms = 0.0;
        }
        let mut chunk = delayed(chunk, wait);
        chunk.events.splice(0..0, freed.events);
        Ok(self.hand_out(from, chunk))
    }

    /// returns the releases of anything still held, modifiers last in first out, as a person lets
    /// go of what an intent dropped partway or a takeover left down.
    fn let_go_all(&mut self) -> Line {
        let mut line = Line::default();
        for (index, held) in std::mem::take(&mut self.intents.held)
            .into_iter()
            .rev()
            .enumerate()
        {
            if index > 0 {
                line.wait(heuristic::lognormal(&mut self.rng, heuristic::CHORD_GAP));
            }
            line.push(match held {
                Held::Key(key) => Action::KeyUp(key),
                Held::Button(button) => Action::Up { button, count: 1 },
            });
        }
        line
    }

    /// returns what is left of the pause the user took between the last kind of action and this
    /// one, once the caller's idle time is spent. pauses were measured from a release, so the
    /// hand staying put at the end of the last chunk counts as spent too.
    fn paced(&mut self, intent: &Intent, pace: Pace) -> Result<f64, String> {
        let (Some(idle), Some(kind), Some(last)) =
            (pace.idle_ms, intent.kind(), self.intents.last_kind)
        else {
            return Ok(0.0);
        };
        let lingered = self
            .intents
            .last
            .as_ref()
            .and_then(|handed| handed.events.last())
            .filter(|event| event.action == Action::Wait)
            .map_or(0.0, |event| event.wait_ms);
        let pause = self.pause(last, kind, pace.shown, pace.new_step)?;
        Ok((pause - idle - lingered).max(0.0))
    }

    /// returns whether the hand is on the keys: the input that went last, if the caller knows, or
    /// the last intent.
    fn on_keys(&self, since_key: Option<f64>, since_mouse: Option<f64>) -> bool {
        match (since_key, since_mouse) {
            (Some(key), Some(mouse)) => key < mouse,
            _ => self.intents.last_kind == Some("key"),
        }
    }

    fn start_find(&mut self) -> Chunk {
        let at = self.position();
        self.intents.active = Some(Active {
            intent: Intent::FindPointer,
            stage: Stage::Find,
            target: Target {
                x: at.0,
                y: at.1,
                width: 0.0,
                height: 0.0,
            },
            aim: at,
            looks: 0,
            release: (0.0, 0.0),
            settle: None,
            lag: 0.0,
        });
        let mut line = Line::default();
        self.search(&mut line, true);
        line.end(Then::Glance)
    }

    /// moves the pointer so it shows where it is: first a stroke toward the middle of the screen,
    /// then nudges as a resting hand makes, but at once. a lost pointer may sit at an edge, where it
    /// shows little and cannot go further, and the tracked position cannot say so, since a reach
    /// that ran into the edge is what lost it. so the search starts inward from any edge or corner,
    /// as a person does with a cursor lost in one.
    fn search(&mut self, line: &mut Line, first: bool) {
        let from = self.position();
        if first {
            let inward = self.inward(from);
            let plan = self.fix_stroke(from, inward);
            let reports = self.send(from, inward, plan, false);
            self.moves(line, from, &reports);
            return;
        }
        let mut nudge = self.fidget();
        if let Some(start) = nudge.first_mut() {
            start.wait_ms = 0.0;
        }
        self.moves(line, from, &nudge);
    }

    /// returns a point a stroke from `at` toward the middle of the screen on each axis, so it
    /// leaves any edge or corner the pointer may really be in.
    fn inward(&self, at: (f64, f64)) -> (f64, f64) {
        let toward = |at: f64, size: f64| at + INWARD_PX.copysign(size / 2.0 - at);
        (
            toward(at.0, self.tuning.screen_width),
            toward(at.1, self.tuning.screen_height),
        )
    }

    /// ends a search once the pointer is seen, nudges again if not, and gives up after a while.
    fn searched(&mut self, active: &mut Active, facts: &[Fact]) -> Chunk {
        let seen = facts.iter().find_map(|fact| match *fact {
            Fact::Pointer(x, y) => Some((x, y)),
            _ => None,
        });
        if let Some(at) = seen {
            self.see(at.0, at.1);
            return Line::default().end(Then::Done);
        }
        active.looks += 1;
        if active.looks >= MAX_FINDS {
            return Line::default().end(Then::Lost);
        }
        let mut line = Line::default();
        self.search(&mut line, false);
        line.end(Then::Glance)
    }

    /// takes what the caller saw. a takeover ends the intent at once, even after its last chunk.
    pub fn observe(&mut self, fact: Fact) -> Result<(), String> {
        if let Fact::TakenOver(count) = fact {
            self.taken_over(count);
            return Ok(());
        }
        if self.intents.active.is_none() {
            return Err("no intent is under way".to_string());
        }
        self.intents.facts.push(fact);
        Ok(())
    }

    /// returns the next chunk of the intent under way, given what was seen since the last one.
    /// after a takeover that left keys or buttons down, it lets go of them.
    pub fn next_chunk(&mut self) -> Result<Chunk, String> {
        let from = self.position();
        if std::mem::take(&mut self.intents.releasing) {
            let freed = self.let_go_all().end(Then::Done);
            return Ok(self.hand_out(from, freed));
        }
        let mut active = self.intents.active.take().ok_or("no intent is under way")?;
        let facts = std::mem::take(&mut self.intents.facts);
        let chunk = self.advance(&mut active, &facts)?;
        if chunk.then == Then::Glance {
            self.intents.active = Some(active);
        }
        Ok(self.hand_out(from, chunk))
    }

    fn hand_out(&mut self, from: (f64, f64), chunk: Chunk) -> Chunk {
        let mut at = from;
        for event in &chunk.events {
            match event.action {
                Action::Move { x, y, .. } => at = (x, y),
                Action::Down { .. } => self.intents.pressed_at = Some(at),
                _ => {}
            }
        }
        let held = std::mem::take(&mut self.intents.held);
        self.intents.held = holding(&held, &chunk.events);
        let events = chunk.events.clone();
        self.intents.last = Some(Handed { from, events, held });
        chunk
    }

    fn approach(&mut self, intent: Intent) -> Result<Chunk, String> {
        let target = intent.target().ok_or("this intent has no target")?;
        let mut active = Active {
            intent,
            stage: Stage::Reach,
            target,
            aim: target.middle(),
            looks: 0,
            release: (0.0, 0.0),
            settle: None,
            lag: 0.0,
        };
        active.aim = self.aim_for(&active)?;
        let mut line = Line::default();
        self.reach_to(&mut line, active.aim, active.region().size(), false);
        self.hold_down(&mut active, &mut line)?;
        self.intents.active = Some(active);
        Ok(line.end(Then::Glance))
    }

    /// puts an intent's modifiers down in order, the last of them its lead before the press, which
    /// may be before the reach begins.
    fn hold_down(&mut self, active: &mut Active, line: &mut Line) -> Result<(), String> {
        let keys = active.intent.keys().to_vec();
        if keys.is_empty() {
            return Ok(());
        }
        let drag = matches!(active.intent, Intent::Drag { .. });
        let (lead, lag) = self.modifier_times(drag, keys.len())?;
        active.lag = lag;
        let mut press_at = line.length();
        if !matches!(active.intent, Intent::Move { .. }) {
            let settle = self.settle();
            active.settle = Some(settle);
            press_at += settle;
        }
        let gaps: Vec<f64> = (1..keys.len())
            .map(|_| heuristic::lognormal(&mut self.rng, heuristic::CHORD_GAP))
            .collect();
        let mut at = press_at - lead - gaps.iter().sum::<f64>();
        if at < 0.0 {
            line.later(-at);
            at = 0.0;
        }
        for (index, key) in keys.into_iter().enumerate() {
            if index > 0 {
                at += gaps[index - 1];
            }
            line.insert(at, Action::KeyDown(key));
        }
        Ok(())
    }

    /// lets an intent's modifiers come up in reverse, the first its lag after the release, or
    /// after arriving for a move.
    fn let_up(&mut self, active: &Active, line: &mut Line) {
        let keys = active.intent.keys();
        let mut at = line.last_time(|action| matches!(action, Action::Up { .. })) + active.lag;
        for (index, key) in keys.iter().rev().enumerate() {
            if index > 0 {
                at += heuristic::lognormal(&mut self.rng, heuristic::CHORD_GAP);
            }
            line.insert(at, Action::KeyUp(key.clone()));
        }
    }

    /// lets go of a given up intent's modifiers once the person sees it is gone.
    fn give_up(&mut self, active: &Active, line: &mut Line) {
        if active.intent.keys().is_empty() {
            return;
        }
        line.wait(heuristic::correction_pause(&mut self.rng));
        for (index, key) in active.intent.keys().iter().rev().enumerate() {
            if index > 0 {
                line.wait(heuristic::lognormal(&mut self.rng, heuristic::CHORD_GAP));
            }
            line.push(Action::KeyUp(key.clone()));
        }
    }

    /// returns where the hand aims: a point of the region chosen as the user chose where to
    /// press, or the drop point itself.
    fn aim_for(&mut self, active: &Active) -> Result<(f64, f64), String> {
        if active.stage == Stage::Carry {
            return Ok(active.target.middle());
        }
        let region = active.region();
        let (off_x, off_y) = self.press_offset(region.width, region.height)?;
        Ok((
            region.x + region.width * off_x,
            region.y + region.height * off_y,
        ))
    }

    fn reach_to(&mut self, line: &mut Line, aim: (f64, f64), size: (f64, f64), carrying: bool) {
        let from = self.position();
        let plan = self.move_to(aim, size, carrying);
        self.moves(line, from, &plan);
    }

    fn moves(&self, line: &mut Line, from: (f64, f64), reports: &[Report]) {
        let mut at = from;
        for (report, step) in reports.iter().zip(self.host.motion(reports)) {
            at = (at.0 + step.0, at.1 + step.1);
            line.wait(report.wait_ms);
            line.push(Action::Move {
                dx: report.dx,
                dy: report.dy,
                x: at.0,
                y: at.1,
            });
        }
    }

    fn advance(&mut self, active: &mut Active, facts: &[Fact]) -> Result<Chunk, String> {
        if active.stage == Stage::Find {
            return Ok(self.searched(active, facts));
        }
        let mut line = Line::default();
        match self.looked(active, facts, &mut line)? {
            Look::Lost => {
                self.give_up(active, &mut line);
                return Ok(line.end(Then::Lost));
            }
            Look::Again => return Ok(line.end(Then::Glance)),
            Look::Fine => {}
        }
        let pressing = matches!(
            (&active.intent, active.stage),
            (
                Intent::Click { .. } | Intent::Hold { .. } | Intent::Drag { .. },
                Stage::Reach
            )
        );
        if pressing {
            let settle = active.settle.take().unwrap_or_else(|| self.settle());
            line.wait(settle);
        }
        let then = match (active.intent.clone(), active.stage) {
            (_, Stage::Carry) => {
                self.let_go(active, &mut line);
                Then::Done
            }
            (Intent::Click { button, clicks, .. }, _) => {
                self.press(active.target, button, clicks, &mut line)?;
                Then::Done
            }
            (Intent::Hold { ms, .. }, _) => {
                self.press_for(ms, &mut line)?;
                Then::Done
            }
            (Intent::Drag { to, drop, .. }, _) => {
                self.pick_up(active, (to, drop), &mut line)?;
                Then::Glance
            }
            _ => Then::Done,
        };
        if then == Then::Done {
            self.let_up(active, &mut line);
        }
        Ok(line.end(then))
    }

    /// reacts to what was seen: a target gone or covered is given up, one that moved is reached
    /// again, and a pointer seen off the aim may be fixed.
    fn looked(
        &mut self,
        active: &mut Active,
        facts: &[Fact],
        line: &mut Line,
    ) -> Result<Look, String> {
        let (mut seen, mut moved) = (None, None);
        for fact in facts {
            match *fact {
                Fact::Target(None) | Fact::OnTarget(false) => return Ok(Look::Lost),
                Fact::Target(Some(target)) => moved = Some(target),
                Fact::Pointer(x, y) => seen = Some((x, y)),
                Fact::OnTarget(true) | Fact::TakenOver(_) => {}
            }
        }
        let carrying = active.stage == Stage::Carry;
        if let Some(target) = moved.filter(|target| target.shifted(&active.target)) {
            if active.looks >= MAX_LOOKS {
                return Ok(Look::Lost);
            }
            if let Some(at) = seen {
                self.see(at.0, at.1);
            }
            active.looks += 1;
            active.target = target;
            active.aim = self.aim_for(active)?;
            line.wait(heuristic::correction_pause(&mut self.rng));
            self.reach_to(line, active.aim, active.region().size(), carrying);
            return Ok(Look::Again);
        }
        let Some(at) = seen else {
            return Ok(Look::Fine);
        };
        let region = active.region();
        let fix = if active.looks < MAX_LOOKS {
            self.fix(at, active.aim, (region.middle(), region.size()), carrying)
        } else {
            self.see(at.0, at.1);
            Vec::new()
        };
        if fix.is_empty() {
            return Ok(Look::Fine);
        }
        active.looks += 1;
        self.moves(line, at, &fix);
        Ok(Look::Again)
    }

    fn press(
        &mut self,
        target: Target,
        button: usize,
        clicks: u32,
        line: &mut Line,
    ) -> Result<(), String> {
        let (single, leave) = self.click_times(target.width, target.height, button)?;
        let presses = if clicks > 1 {
            self.double_presses(target.width, clicks)?
        } else {
            vec![(0.0, single)]
        };
        for (count, (up, hold)) in (1..).zip(presses) {
            line.wait(up);
            line.push(Action::Down { button, count });
            if count == 1 {
                self.held(line, hold);
            } else {
                line.wait(hold);
            }
            line.push(Action::Up { button, count });
        }
        line.wait(leave);
        Ok(())
    }

    /// returns (time up before, hold) for each press of a double click or more, timed as the
    /// user's double clicks were rather than as single clicks.
    fn double_presses(&mut self, width: f64, clicks: u32) -> Result<Vec<(f64, f64)>, String> {
        let (first, up, second) = self.double_times(width)?;
        let mut presses = vec![(0.0, first), (up, second)];
        while presses.len() < clicks as usize {
            let (_, up, second) = self.double_times(width)?;
            presses.push((up, second));
        }
        Ok(presses)
    }

    /// holds a press, with the hand's rare drift halfway through.
    fn held(&mut self, line: &mut Line, hold: f64) {
        let (dx, dy) = self.click_drift();
        if (dx, dy) == (0, 0) {
            line.wait(hold);
            return;
        }
        line.wait(hold / 2.0);
        let (x, y) = self.position();
        line.push(Action::Move { dx, dy, x, y });
        line.wait(hold / 2.0);
    }

    fn press_for(&mut self, ms: f64, line: &mut Line) -> Result<(), String> {
        line.push(Action::Down {
            button: 0,
            count: 1,
        });
        let held = self.hold_time(ms, false)?;
        let home = self.position();
        self.waver_for(line, held, home);
        line.push(Action::Up {
            button: 0,
            count: 1,
        });
        Ok(())
    }

    /// presses, waits as the user did before moving, and carries to the drop point, which a
    /// person checks before letting go.
    fn pick_up(
        &mut self,
        active: &mut Active,
        (to, drop): ((f64, f64), (f64, f64)),
        line: &mut Line,
    ) -> Result<(), String> {
        line.push(Action::Down {
            button: 0,
            count: 1,
        });
        let from = self.position();
        let distance = (to.0 - from.0).hypot(to.1 - from.1);
        let (before, moving, after) = self.drag_times(distance, drop.0, drop.1)?;
        let leave = self
            .click_times(active.target.width, active.target.height, 0)?
            .1;
        line.wait(before);
        let carried = self.carry(to, moving);
        self.moves(line, from, &carried);
        active.release = (after, leave);
        active.stage = Stage::Carry;
        active.target = Target {
            x: to.0,
            y: to.1,
            width: drop.0,
            height: drop.1,
        };
        active.aim = to;
        Ok(())
    }

    fn let_go(&mut self, active: &Active, line: &mut Line) {
        line.wait(active.release.0);
        line.push(Action::Up {
            button: 0,
            count: 1,
        });
        line.wait(active.release.1);
    }

    /// turns the wheel, with the hand's drift as moves after the notches it came with. a hand
    /// outside the pane to scroll moves into it first, which the user's pauses count as scrolling.
    fn wheel(&mut self, notches: i32, pane: Option<Target>) -> Result<Line, String> {
        let mut line = Line::default();
        if let Some(pane) = pane.filter(|pane| !inside(self.position(), pane)) {
            let (off_x, off_y) = self.press_offset(pane.width, pane.height)?;
            let aim = (pane.x + pane.width * off_x, pane.y + pane.height * off_y);
            self.reach_to(&mut line, aim, pane.size(), false);
        }
        let from = self.position();
        let steps = self.scroll_steps(notches)?;
        let mut drift = self.host.motion(&drift_reports(&steps)).into_iter();
        let mut at = from;
        for step in steps {
            line.wait(step.wait_ms);
            line.push(Action::Wheel {
                notches: step.notch,
            });
            if (step.dx, step.dy) != (0, 0) {
                let moved = drift.next().unwrap_or_default();
                at = (at.0 + moved.0, at.1 + moved.1);
                line.push(Action::Move {
                    dx: step.dx,
                    dy: step.dy,
                    x: at.0,
                    y: at.1,
                });
            }
        }
        Ok(line)
    }

    /// types text, without any mistakes at all when asked.
    fn type_text(&mut self, text: &str, terminal: bool, mistakes: bool) -> Result<Line, String> {
        if mistakes {
            return Ok(key_line(self.typing(text, terminal)?));
        }
        let kept = (self.mistake_rate, self.tuning.typo_rate);
        (self.mistake_rate, self.tuning.typo_rate) = (0.0, 0.0);
        let typed = self.typing(text, terminal);
        (self.mistake_rate, self.tuning.typo_rate) = kept;
        Ok(key_line(typed?))
    }

    fn hold_key(&mut self, key: &str, ms: f64) -> Result<Line, String> {
        let mut line = Line::default();
        line.push(Action::KeyDown(key.to_string()));
        line.wait(self.hold_time(ms, true)?);
        line.push(Action::KeyUp(key.to_string()));
        Ok(line)
    }

    /// holds each modifier down in turn, taps the last key, and lets the modifiers go in reverse,
    /// timed as the user pressed shortcuts. the key always comes up first, as theirs did.
    fn chord(&mut self, keys: &[String]) -> Result<Line, String> {
        let (last, held) = keys.split_last().ok_or("a chord needs a key")?;
        let mut line = Line::default();
        if held.is_empty() {
            line.push(Action::KeyDown(last.clone()));
            line.wait(self.key_hold(last)?);
            line.push(Action::KeyUp(last.clone()));
            return Ok(line);
        }
        let (lead, hold, lag) = self.chord_times(held.len(), last)?;
        for (index, key) in held.iter().enumerate() {
            if index > 0 {
                line.wait(heuristic::lognormal(&mut self.rng, heuristic::CHORD_GAP));
            }
            line.push(Action::KeyDown(key.clone()));
        }
        line.wait(lead);
        line.push(Action::KeyDown(last.clone()));
        line.wait(hold);
        line.push(Action::KeyUp(last.clone()));
        line.wait(lag);
        for (index, key) in held.iter().rev().enumerate() {
            if index > 0 {
                line.wait(heuristic::lognormal(&mut self.rng, heuristic::CHORD_GAP));
            }
            line.push(Action::KeyUp(key.clone()));
        }
        Ok(line)
    }

    /// leaves the hand resting for `ms`, `rested` after the mouse was last used, with the whole
    /// nudges that fit. a nudge that would run past the end is taken back, so the hand stays where
    /// the last one left it. a hand on the keys keeps the mouse still, as the user's did after
    /// typing, and so does one resting longer than any recorded rest.
    fn rest(&mut self, ms: f64, on_keys: bool, rested: f64) -> Line {
        let (mut line, mut spent) = (Line::default(), 0.0);
        if on_keys {
            line.wait(ms);
            return line;
        }
        let nudging = ms.min(LONGEST_REST_MS - rested);
        loop {
            let from = self.position();
            let nudge = self.fidget();
            let took: f64 = nudge.iter().map(|report| report.wait_ms).sum();
            if spent + took > nudging || took <= 0.0 {
                self.played(0);
                break;
            }
            spent += took;
            self.moves(&mut line, from, &nudge);
        }
        line.wait(ms - spent);
        line
    }

    /// keeps a button down for `ms` with the bursts that fit, the hand wavering near `home`, where
    /// the press began, as the user's held presses did. a burst that would run past the end is
    /// taken back.
    fn waver_for(&mut self, line: &mut Line, ms: f64, home: (f64, f64)) {
        let mut spent = 0.0;
        loop {
            let from = self.position();
            let burst = self.waver(home);
            let took: f64 = burst.iter().map(|report| report.wait_ms).sum();
            if spent + took > ms || took <= 0.0 {
                self.played(0);
                break;
            }
            spent += took;
            self.moves(line, from, &burst);
        }
        line.wait(ms - spent);
    }

    /// reads a passage of `words` for as long as the user would, the hand moving over it as theirs
    /// did while reading, given the passage as (left, top, width, height).
    fn read_words(&mut self, passage: [f64; 4], lines: f64, words: f64) -> Result<Line, String> {
        let ms = self.read_time(words)?;
        let from = self.position();
        let path = self.read(passage, lines, ms);
        let mut line = Line::default();
        self.moves(&mut line, from, &path);
        let spent: f64 = path.iter().map(|report| report.wait_ms).sum();
        line.wait(ms - spent);
        Ok(line)
    }

    /// ends the intent where a person took over: the pointer where the last event that went out
    /// left it, and the hand's desk without the counts that never went.
    fn taken_over(&mut self, count: usize) {
        self.intents.active = None;
        self.intents.facts.clear();
        let Some(last) = self.intents.last.take() else {
            return;
        };
        let (sent, unsent) = last.events.split_at(count.min(last.events.len()));
        self.intents.held = holding(&last.held, sent);
        self.intents.releasing = !self.intents.held.is_empty();
        let at = sent
            .iter()
            .rev()
            .find_map(Event::point)
            .unwrap_or(last.from);
        let left = unsent
            .iter()
            .filter_map(Event::counts)
            .fold((0.0, 0.0), |sum, step| (sum.0 + step.0, sum.1 + step.1));
        heuristic::note_desk(&mut self.hand, -left.0, -left.1, &self.tuning);
        self.set_position(at.0, at.1, false);
        // the person moved the mouse as well, so the next sighting only says where the pointer is
        self.note_desk(0.0, 0.0);
    }
}
