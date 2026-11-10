//! the hand: every page's pointer and key input, played through the core's intents and key stream
//! on one model and one output, as a person has one hand and one pointer, with the page looked at
//! between chunks as a person glances.

use crate::keys::{self, Keyboard};
use crate::output::{BUTTONS, KEY, MOUSE, Output, Page};
use human::{Action, Chunk, Event, Fact, Intent, Model, Pace, Target, Then};
use serde_json::{Value, json};
use std::path::Path;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

pub const HEURISTIC: &str = "heuristic";
// an element longer than this on a side, such as the body, is no target, so along that side the
// hand aims near the point the client chose
const MAX_TARGET_PX: f64 = 400.0;
const NEAR_PX: f64 = 24.0;
// reports go out at 125 Hz, as a usb mouse sends them, rather than one a millisecond
const REPORT_MS: f64 = 8.0;
// a second press this soon after a release, and this near the same point, ends a double click
const DOUBLE_MS: f64 = 500.0;
const DOUBLE_PX: f64 = 4.0;
const DROP_PX: f64 = 16.0;
// a pointer read further than this from where the hand sent it was moved by someone else. an X
// pointer sits on whole pixels, so it reads up to a pixel off
const TAKEN_PX: f64 = 3.0;
// a press the client holds open wavers a slice at a time, cut short when the client sends more
const HELD_SLICE_MS: f64 = 60000.0;
// a press held past any click's hold, which the core keeps under 400 ms, is a hold let go on a cue
const CUED_HOLD_MS: f64 = 1000.0;
const CUE_POLL: Duration = Duration::from_millis(20);
const LOST: &str = "the target was lost before the press";
const MS_PER_SECOND: f64 = 1000.0;
const NOTCH_DELTA: f64 = 100.0;
const TAKEN: &str = "a person took over the pointer";
const NO_PAGE: &str = "no page is under way";
const STOPPED: &str = "the hand has stopped";
// the focused field's middle, size, and how much text it holds, or nothing when no field has focus
const FOCUSED: &str = "(() => { const e = document.activeElement; \
    if (!e || e === document.body || e === document.documentElement) return null; \
    const r = e.getBoundingClientRect(); \
    const text = 'value' in e ? String(e.value) : e.isContentEditable ? e.textContent : ''; \
    return [r.x + r.width / 2, r.y + r.height / 2, r.width, r.height, text.length]; })()";
const SELECT_ALL: [&str; 2] = ["Control", "a"];
const QUIET_POLL: Duration = Duration::from_millis(50);
const QUIET: Duration = Duration::from_secs(2);
// clients give a command 60 s, so the hand gives up a little before they do
const PATIENCE_LIMIT: Duration = Duration::from_secs(55);

fn read_json(path: &str) -> Result<Value, String> {
    let text = std::fs::read_to_string(Path::new(path)).map_err(|error| error.to_string())?;
    serde_json::from_str(&text).map_err(|error| error.to_string())
}

/// loads a model file, or the heuristic. a trained one shows its motion as the recorded desktop
/// moved, as autoplay does, since a page has no pointer acceleration of its own.
pub fn load(path: &str, seed: u64) -> Result<Model, String> {
    let mut model = match path {
        HEURISTIC => Model::heuristic(&Value::Null, seed),
        _ => {
            let exported = read_json(path).map_err(|error| format!("{path}: {error}"))?;
            let mut model = Model::from_json(&exported, seed)?;
            model.configure(&json!({"desktop_curve": 1}));
            if let Some(gain) = exported["desktop"]["pixels_per_count"].as_f64() {
                model.configure(&json!({"gain": gain}));
            }
            model
        }
    };
    model.configure(&json!({"report_ms": REPORT_MS}));
    Ok(model)
}

fn square(at: (f64, f64), size: f64) -> Target {
    let (x, y) = at;
    Target {
        x,
        y,
        width: size,
        height: size,
    }
}

fn inside(at: (f64, f64), target: &Target) -> bool {
    (at.0 - target.x).abs() <= target.width / 2.0 && (at.1 - target.y).abs() <= target.height / 2.0
}

fn distance(a: (f64, f64), b: (f64, f64)) -> f64 {
    (a.0 - b.0).hypot(a.1 - b.1)
}

fn millis(since: Instant) -> f64 {
    since.elapsed().as_secs_f64() * MS_PER_SECOND
}

fn after(ms: f64) -> Duration {
    Duration::from_secs_f64(ms.max(0.0) / MS_PER_SECOND)
}

fn sleep_until(deadline: Instant) {
    let now = Instant::now();
    if deadline > now {
        thread::sleep(deadline - now);
    }
}

/// what the hand aims at: the element under the client's point, which it looks for again at each
/// glance, and where in it the point was.
struct Aim {
    node: Option<i64>,
    element: Target,
    offset: (f64, f64),
}

impl Aim {
    fn point(at: (f64, f64)) -> Self {
        Self {
            node: None,
            element: square(at, NEAR_PX),
            offset: (0.0, 0.0),
        }
    }

    fn target(&self) -> Target {
        self.within(self.element)
    }

    /// returns the part of an element the hand aims into: all of it, or near the client's point
    /// along a side too long to be a target.
    fn within(&self, element: Target) -> Target {
        let side = |middle: f64, size: f64, offset: f64| match size > MAX_TARGET_PX {
            true => (middle + offset, NEAR_PX),
            false => (middle, size),
        };
        let (x, width) = side(element.x, element.width, self.offset.0);
        let (y, height) = side(element.y, element.height, self.offset.1);
        Target {
            x,
            y,
            width,
            height,
        }
    }
}

/// a press played through its button going down, with the rest of its click kept for the release.
struct Pressed {
    at: (f64, f64),
    since: Instant,
    width: f64,
    rest: Vec<Event>,
    dragged: bool,
}

/// the last release, for telling a double click's second press.
struct Released {
    point: (f64, f64),
    at: Instant,
    width: f64,
    page: Option<String>,
}

/// how a client's command waits out a person who took over partway: until they leave the pointer
/// alone for `quiet`, then it plays again, or it fails once `limit` has passed since it began.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Patience {
    pub quiet: Duration,
    pub limit: Duration,
}

impl Default for Patience {
    fn default() -> Self {
        Self {
            quiet: QUIET,
            limit: PATIENCE_LIMIT,
        }
    }
}

/// the one hand every page's input goes through, played in order on a thread of its own. clones
/// are handles to the same hand.
#[derive(Clone)]
pub struct Hand {
    sender: mpsc::Sender<Job>,
}

/// what the hand is given to play: a client's command for a page, or a host's own intent or hold.
enum Job {
    Page(Page, Value),
    Act(Intent, Pace, mpsc::Sender<Result<Played, Stop>>),
    Hold(Target, Cue, f64, mpsc::Sender<Result<Hold, Stop>>),
}

/// what a host's hold waits for, asked every few milliseconds while the button is down: true once
/// the cue shows.
pub type Cue = Box<dyn FnMut() -> Result<bool, String> + Send>;

/// a host's hold played to its end: whether its cue came before the cap, how long the button was
/// down, and how many events went out.
#[derive(Clone, Debug, PartialEq)]
pub struct Hold {
    pub cued: bool,
    pub held_ms: f64,
    pub events: usize,
}

/// a host intent played to its end: how many events went out, and how it ended.
#[derive(Clone, Debug, PartialEq)]
pub struct Played {
    pub events: usize,
    pub then: Then,
}

/// why a host intent stopped short: a person took the pointer after `sent` events went out, or
/// something failed.
#[derive(Clone, Debug, PartialEq)]
pub enum Stop {
    TakenOver { sent: usize },
    Failed(String),
}

impl std::fmt::Display for Stop {
    fn fmt(&self, formatter: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Self::TakenOver { sent } => write!(formatter, "{TAKEN} after {sent} events"),
            Self::Failed(error) => formatter.write_str(error),
        }
    }
}

impl Hand {
    /// starts the hand on a model and an output. a host that moves the same pointer itself can
    /// share the model, and the hand goes on from wherever the output says the pointer is.
    pub fn start(model: Arc<Mutex<Model>>, output: Box<dyn Output>) -> Self {
        Self::patient(model, output, Patience::default())
    }

    /// starts the hand with its own patience for clients' commands a person interrupts.
    pub fn patient(model: Arc<Mutex<Model>>, output: Box<dyn Output>, patience: Patience) -> Self {
        let (sender, receiver) = mpsc::channel();
        let player = Player::new(model, output, patience);
        thread::spawn(move || player.run(&receiver));
        Self { sender }
    }

    /// plays a host's own intent at screen pixels, in turn with every client's input, and returns
    /// once it has played. with no idle time in `pace`, the time since the hand last played counts,
    /// so the hand waits whatever is left of the user's pause.
    pub fn act(&self, intent: Intent, pace: Pace) -> Result<Played, Stop> {
        let (reply, answer) = mpsc::channel();
        let stopped = |_| Stop::Failed(STOPPED.into());
        self.sender
            .send(Job::Act(intent, pace, reply))
            .map_err(stopped)?;
        answer.recv().map_err(|_| Stop::Failed(STOPPED.into()))?
    }

    /// presses a target at screen pixels and holds it, wavering as the user's holds did, until
    /// `cue` says so, then lets go after the user's reaction to a cue. at `cap_ms` it lets go at
    /// once, and the answer says the cue never came.
    pub fn hold_until(&self, target: Target, cue: Cue, cap_ms: f64) -> Result<Hold, Stop> {
        let (reply, answer) = mpsc::channel();
        let stopped = |_| Stop::Failed(STOPPED.into());
        self.sender
            .send(Job::Hold(target, cue, cap_ms, reply))
            .map_err(stopped)?;
        answer.recv().map_err(|_| Stop::Failed(STOPPED.into()))?
    }

    /// plays one input command for a page, and answers the client once it has played.
    pub(crate) fn send(&self, page: Page, message: Value) {
        if let Err(mpsc::SendError(Job::Page(page, message))) =
            self.sender.send(Job::Page(page, message))
        {
            page.reply(&message, Err(STOPPED.into()));
        }
    }
}

/// the hand's state on its own thread. points are on the model's screen, the frame the output
/// gives, whose corner sits at `origin` in the page's pixels, and are turned into the page's
/// pixels only on the way out.
struct Player {
    model: Arc<Mutex<Model>>,
    output: Box<dyn Output>,
    page: Option<Page>,
    front: Option<String>,
    origin: (f64, f64),
    at: Option<(f64, f64)>,
    button: Option<usize>,
    modifiers: u8,
    sent: Vec<u8>,
    keyboard: Keyboard,
    pressed: Option<Pressed>,
    released: Option<Released>,
    played: Instant,
    stepped: Option<Instant>,
    /// whether a key just went down that made its own character, so a client's `char` event for
    /// it would type it again
    typed: bool,
    dispatched: usize,
    taken: Option<usize>,
    /// whether a takeover let go of a press, which has landed, so the client's release only answers
    dropped: bool,
    patience: Patience,
}

impl Player {
    fn new(model: Arc<Mutex<Model>>, output: Box<dyn Output>, patience: Patience) -> Self {
        Self {
            model,
            output,
            dropped: false,
            patience,
            page: None,
            front: None,
            origin: (0.0, 0.0),
            at: None,
            button: None,
            modifiers: 0,
            sent: Vec::new(),
            keyboard: Keyboard::default(),
            pressed: None,
            released: None,
            played: Instant::now(),
            stepped: None,
            typed: false,
            dispatched: 0,
            taken: None,
        }
    }

    /// plays what comes in turn, and wavers through any press a client holds open.
    fn run(mut self, receiver: &Receiver<Job>) {
        let mut waiting = None;
        loop {
            let Some(job) = waiting.take().or_else(|| receiver.recv().ok()) else {
                return;
            };
            match job {
                Job::Page(page, message) => {
                    let result = self.patiently(&page, &message);
                    page.reply(&message, result);
                }
                Job::Act(intent, pace, reply) => {
                    let _ = reply.send(self.act(intent, pace));
                }
                Job::Hold(target, mut cue, cap_ms, reply) => {
                    let _ = reply.send(self.hold_until(target, &mut cue, cap_ms));
                }
            }
            if self.held_open() {
                waiting = self.hold_open(receiver);
            }
        }
    }

    /// plays a host's gesture on the screen itself, with no page, and says how it stopped short.
    fn host<T>(&mut self, gesture: impl FnOnce(&mut Self) -> Result<T, String>) -> Result<T, Stop> {
        (self.page, self.front) = (None, None);
        (self.dispatched, self.taken) = (0, None);
        match (self.locate().and_then(|()| gesture(self)), self.taken) {
            (Ok(done), _) => Ok(done),
            (Err(_), Some(sent)) => Err(Stop::TakenOver { sent }),
            (Err(error), None) => Err(Stop::Failed(error)),
        }
    }

    /// plays a host's intent, glancing only at the pointer, since a host target has no element to
    /// find again.
    fn act(&mut self, intent: Intent, pace: Pace) -> Result<Played, Stop> {
        let then = self.host(|player| {
            let chunk = player.begin(intent, pace)?;
            player.run_intent(chunk, None)
        })?;
        Ok(Played {
            events: self.dispatched,
            then,
        })
    }

    fn hold_until(&mut self, target: Target, cue: &mut Cue, cap_ms: f64) -> Result<Hold, Stop> {
        let (cued, held_ms) = self.host(|player| player.hold_on(target, cue, cap_ms))?;
        Ok(Hold {
            cued,
            held_ms,
            events: self.dispatched,
        })
    }

    /// presses a host target and wavers until the cue shows or the cap passes, then lets go a
    /// reaction after the cue, or at once at the cap, and returns whether the cue came and how long
    /// the button was down. a cue that fails lets go too.
    fn hold_on(
        &mut self,
        target: Target,
        cue: &mut Cue,
        cap_ms: f64,
    ) -> Result<(bool, f64), String> {
        let click = Intent::Click {
            target,
            button: 0,
            clicks: 1,
            keys: Vec::new(),
        };
        if !self.press_down(click, None, target.width)? {
            return Err(LOST.into());
        }
        let since = Instant::now();
        let cap = since + after(cap_ms);
        let watched = self.watch(cue, cap);
        let wait = match watched {
            Ok(true) => self.model()?.cue_reaction(false),
            _ => 0.0,
        };
        let held_ms = millis(since) + wait;
        if let Some(pressed) = self.pressed.take() {
            self.let_go(pressed, Some(wait))?;
        }
        Ok((watched?, held_ms))
    }

    /// wavers with the button down until the cue shows or `cap` passes, and returns which.
    fn watch(&mut self, cue: &mut Cue, cap: Instant) -> Result<bool, String> {
        loop {
            let left = cap.saturating_duration_since(Instant::now()).as_secs_f64() * MS_PER_SECOND;
            if left <= 0.0 {
                return Ok(false);
            }
            let chunk = self
                .model()?
                .begin(Intent::Held { ms: left }, Pace::default())?;
            if let Some(cued) = self.play_watching(&chunk.events, cue, cap)? {
                return Ok(cued);
            }
        }
    }

    /// plays events on one clock, asking the cue as it goes, until it shows, fails, or `cap`
    /// passes, which cut them short. returns whether the cue showed, or nothing when the events
    /// ran out first.
    fn play_watching(
        &mut self,
        events: &[Event],
        cue: &mut Cue,
        cap: Instant,
    ) -> Result<Option<bool>, String> {
        let mut deadline = Instant::now();
        for (index, event) in events.iter().enumerate() {
            deadline += after(event.wait_ms);
            loop {
                let shown = cue();
                if !matches!(shown, Ok(false)) || Instant::now() >= cap {
                    self.model()?.observe(Fact::TakenOver(index))?;
                    return shown.map(Some);
                }
                let now = Instant::now();
                if now >= deadline {
                    break;
                }
                thread::sleep((deadline - now).min(CUE_POLL));
            }
            self.check(index)?;
            self.dispatch(&event.action, false)?;
        }
        Ok(None)
    }

    fn model(&self) -> Result<MutexGuard<'_, Model>, String> {
        self.model
            .lock()
            .map_err(|_| "the model was poisoned".to_string())
    }

    /// plays a client's command, which never retries one that failed: a person who takes over
    /// partway is waited out, and the command plays again from wherever they left the pointer, so
    /// it reaches the page once. a press the takeover let go of has landed, and its release only
    /// answers.
    fn patiently(&mut self, page: &Page, message: &Value) -> Result<Value, String> {
        let give_up = Instant::now() + self.patience.limit;
        loop {
            self.taken = None;
            let result = self.input(page.clone(), message);
            if result.is_ok() || self.taken.is_none() || !self.quiet_until(give_up) {
                return result;
            }
        }
    }

    /// waits until nobody has moved the pointer, or acted as the output tells, for the quiet
    /// spell, and returns whether that came before `give_up`.
    fn quiet_until(&mut self, give_up: Instant) -> bool {
        let (mut last, mut still) = (self.read(), Instant::now());
        while Instant::now() < give_up {
            thread::sleep(QUIET_POLL);
            let seen = self.read();
            let moved = matches!((last, seen), (Some(a), Some(b)) if distance(a, b) > TAKEN_PX);
            if self.output.taken_over() || moved {
                (last, still) = (seen, Instant::now());
            }
            if still.elapsed() >= self.patience.quiet {
                return true;
            }
        }
        false
    }

    fn input(&mut self, page: Page, message: &Value) -> Result<Value, String> {
        self.take_up(page)?;
        let params = &message["params"];
        let played = match message["method"].as_str() {
            Some(MOUSE) => self.mouse(params)?,
            Some(KEY) => self.key(params)?,
            Some("Input.insertText") => self.insert(params)?,
            _ => false,
        };
        if played {
            return Ok(json!({}));
        }
        let method = message["method"].as_str().unwrap_or_default();
        self.ask(method, params.clone())
    }

    /// brings a page forward when input goes to it after another.
    fn take_up(&mut self, page: Page) -> Result<(), String> {
        let name = page.name();
        if self.front.as_ref() != Some(&name) {
            self.output.raise(&page)?;
            self.front = Some(name);
        }
        self.page = Some(page);
        Ok(())
    }

    fn ask(&self, method: &str, params: Value) -> Result<Value, String> {
        self.page.as_ref().ok_or(NO_PAGE)?.ask(method, params)
    }

    fn to_page(&self, at: (f64, f64)) -> (f64, f64) {
        (at.0 + self.origin.0, at.1 + self.origin.1)
    }

    fn to_screen(&self, at: (f64, f64)) -> (f64, f64) {
        (at.0 - self.origin.0, at.1 - self.origin.1)
    }

    /// finds the screen as the page sees it, so paths keep to it and a pointer the model never
    /// placed first shows up on it, then starts from wherever the pointer really is.
    fn locate(&mut self) -> Result<(), String> {
        if let Ok(frame) = self.output.frame(self.page.as_ref()) {
            self.origin = (frame.left, frame.top);
            let size = json!({"screen_width": frame.width, "screen_height": frame.height});
            self.model()?.configure(&size);
        }
        let Some(seen) = self.read() else {
            return Ok(());
        };
        let here = self.model()?.position();
        if self.at.is_none() || distance(seen, here) > TAKEN_PX {
            self.model()?.set_position(seen.0, seen.1, false);
            self.at = Some(seen);
        }
        Ok(())
    }

    /// returns where the output says the pointer is, on the model's screen.
    fn read(&mut self) -> Option<(f64, f64)> {
        let seen = self.output.pointer(self.page.as_ref())?;
        Some(self.to_screen(seen))
    }

    fn here(&self) -> Result<(f64, f64), String> {
        match self.at {
            Some(at) => Ok(at),
            None => Ok(self.model()?.position()),
        }
    }

    /// starts an intent, counting the time since the hand last played as idle unless told.
    fn begin(&mut self, intent: Intent, pace: Pace) -> Result<Chunk, String> {
        let pace = Pace {
            idle_ms: pace.idle_ms.or(Some(millis(self.played))),
            ..pace
        };
        self.model()?.begin(intent, pace)
    }

    fn next_chunk(&mut self) -> Result<Chunk, String> {
        self.model()?.next_chunk()
    }

    /// plays chunks until the intent is done or given up, glancing between them.
    fn run_intent(&mut self, mut chunk: Chunk, aim: Option<&Aim>) -> Result<Then, String> {
        loop {
            self.play(&chunk.events)?;
            if chunk.then != Then::Glance {
                return Ok(chunk.then);
            }
            self.glance(aim)?;
            chunk = self.next_chunk()?;
        }
    }

    /// plays events on one clock, and waits for the page to take the last of them.
    fn play(&mut self, events: &[Event]) -> Result<(), String> {
        let acts = |event: &Event| event.action != Action::Wait;
        let last = events.iter().rposition(acts);
        let mut deadline = Instant::now();
        for (index, event) in events.iter().enumerate() {
            deadline += after(event.wait_ms);
            sleep_until(deadline);
            self.check(index)?;
            self.dispatch(&event.action, Some(index) == last)?;
        }
        self.played = Instant::now();
        Ok(())
    }

    /// stops a chunk where a person took over, by the host's word or by moving the pointer away
    /// from where the hand sent it: the model hears how much of it went out, lets go of anything
    /// it left down, and goes on from where the pointer was left.
    fn check(&mut self, index: usize) -> Result<(), String> {
        let person = self.output.taken_over();
        let seen = self.read();
        let moved =
            matches!((self.at, seen), (Some(at), Some(seen)) if distance(seen, at) > TAKEN_PX);
        if !person && !moved {
            return Ok(());
        }
        self.model()?.observe(Fact::TakenOver(index))?;
        self.taken = Some(self.dispatched);
        self.dropped |= self.button.is_some();
        let freed = self.next_chunk().map(|chunk| chunk.events);
        for event in freed.unwrap_or_default() {
            self.dispatch(&event.action, false)?;
        }
        if let Some(seen) = seen {
            self.model()?.set_position(seen.0, seen.1, false);
            self.at = Some(seen);
        }
        self.pressed = None;
        Err(TAKEN.into())
    }

    /// reports what a person would see: the pointer, and where the element is now, or that it is
    /// gone.
    fn glance(&mut self, aim: Option<&Aim>) -> Result<(), String> {
        let (x, y) = match self.read() {
            Some(seen) => seen,
            None => self.here()?,
        };
        self.model()?.observe(Fact::Pointer(x, y))?;
        if let Some(aim) = aim
            && let Some(node) = aim.node
        {
            let seen = self.element(node).ok().map(|element| aim.within(element));
            self.model()?.observe(Fact::Target(seen))?;
        }
        Ok(())
    }

    /// returns the element under a point, as the hand aims at it.
    fn aim(&self, at: (f64, f64)) -> Aim {
        let (x, y) = self.to_page(at);
        let place = json!({"x": x.round() as i64, "y": y.round() as i64,
            "includeUserAgentShadowDOM": true});
        let node = self
            .ask("DOM.getNodeForLocation", place)
            .ok()
            .and_then(|answer| answer["backendNodeId"].as_i64());
        let Some(node) = node else {
            return Aim::point(at);
        };
        match self.element(node) {
            Ok(element) if inside(at, &element) => Aim {
                node: Some(node),
                element,
                offset: (at.0 - element.x, at.1 - element.y),
            },
            _ => Aim::point(at),
        }
    }

    /// returns the box an element shows in the viewport, on the model's screen.
    fn element(&self, node: i64) -> Result<Target, String> {
        let answer = self.ask("DOM.getContentQuads", json!({"backendNodeId": node}))?;
        let quad: Vec<f64> = answer["quads"][0]
            .as_array()
            .ok_or("the element has no box")?
            .iter()
            .filter_map(Value::as_f64)
            .collect();
        let span = |values: Vec<f64>| {
            let low = values.iter().copied().fold(f64::INFINITY, f64::min);
            let high = values.iter().copied().fold(f64::NEG_INFINITY, f64::max);
            ((low + high) / 2.0, high - low)
        };
        let (x, width) = span(quad.iter().step_by(2).copied().collect());
        let (y, height) = span(quad.iter().skip(1).step_by(2).copied().collect());
        let (x, y) = self.to_screen((x, y));
        Ok(Target {
            x,
            y,
            width,
            height,
        })
    }

    fn mouse(&mut self, params: &Value) -> Result<bool, String> {
        let kind = params["type"].as_str().unwrap_or_default();
        let button = BUTTONS.iter().position(|name| params["button"] == *name);
        let known = matches!(kind, "mouseMoved" | "mouseWheel") || button.is_some();
        if !known || (kind == "mouseWheel" && params["deltaY"].as_f64().unwrap_or(0.0) == 0.0) {
            return Ok(false);
        }
        self.locate()?;
        let number = |name: &str| params[name].as_f64().unwrap_or(0.0);
        let at = self.to_screen((number("x"), number("y")));
        let keys = keys::missing(params["modifiers"].as_u64().unwrap_or(0), self.modifiers);
        let count = params["clickCount"].as_u64().unwrap_or(1).max(1) as u32;
        match (kind, button) {
            ("mouseMoved", _) if self.button.is_some() => self.carry(at),
            ("mouseMoved", _) => self.reach(at, keys),
            ("mousePressed", Some(button)) => self.press(at, button, count, keys),
            ("mouseReleased", Some(_)) => self.release(at),
            ("mouseWheel", _) => self.wheel(at, number("deltaY")),
            _ => Ok(false),
        }
    }

    fn reach(&mut self, at: (f64, f64), keys: Vec<String>) -> Result<bool, String> {
        let aim = self.aim(at);
        let target = aim.target();
        let chunk = self.begin(Intent::Move { target, keys }, Pace::default())?;
        self.run_intent(chunk, Some(&aim))?;
        Ok(true)
    }

    /// reaches and presses, keeping the rest of the click for the release. a target that went
    /// away is pressed where the client asked, as it would have been without the proxy.
    fn press(
        &mut self,
        at: (f64, f64),
        button: usize,
        count: u32,
        keys: Vec<String>,
    ) -> Result<bool, String> {
        self.dropped = false;
        if count > 1 && self.double(at, button, count)? {
            return Ok(true);
        }
        let aim = self.aim(at);
        let target = aim.target();
        let click = Intent::Click {
            target,
            button,
            clicks: 1,
            keys,
        };
        let pressed = self.press_down(click, Some(&aim), target.width)?;
        if !pressed {
            self.button = Some(button);
        }
        Ok(pressed)
    }

    /// plays a click through its button going down, keeping the rest for the release, or returns
    /// false once the target was lost.
    fn press_down(&mut self, click: Intent, aim: Option<&Aim>, width: f64) -> Result<bool, String> {
        let mut chunk = self.begin(click, Pace::default())?;
        while chunk.then == Then::Glance {
            self.play(&chunk.events)?;
            self.glance(aim)?;
            chunk = self.next_chunk()?;
        }
        if chunk.then == Then::Lost {
            self.play(&chunk.events)?;
            return Ok(false);
        }
        let split = chunk
            .events
            .iter()
            .position(|event| matches!(event.action, Action::Down { .. }))
            .map_or(chunk.events.len(), |down| down + 1);
        let rest = chunk.events.split_off(split);
        self.play(&chunk.events)?;
        self.keep_pressed(width, rest)
    }

    fn keep_pressed(&mut self, width: f64, rest: Vec<Event>) -> Result<bool, String> {
        self.pressed = Some(Pressed {
            at: self.here()?,
            since: Instant::now(),
            width,
            rest,
            dragged: false,
        });
        Ok(true)
    }

    fn held_open(&self) -> bool {
        self.button.is_some()
            && self
                .pressed
                .as_ref()
                .is_some_and(|pressed| !pressed.dragged)
    }

    /// wavers as the user's held presses did while the client holds one open, and returns the
    /// command that ends the wait.
    fn hold_open(&mut self, receiver: &Receiver<Job>) -> Option<Job> {
        loop {
            let held = Intent::Held { ms: HELD_SLICE_MS };
            let chunk = self.model().ok()?.begin(held, Pace::default());
            match chunk.and_then(|chunk| self.play_until(&chunk.events, receiver)) {
                Ok(Some(next)) => return Some(next),
                Ok(None) => {}
                Err(_) => return receiver.recv().ok(),
            }
        }
    }

    /// plays events on one clock until a command arrives, which cuts them short.
    fn play_until(
        &mut self,
        events: &[Event],
        receiver: &Receiver<Job>,
    ) -> Result<Option<Job>, String> {
        let mut deadline = Instant::now();
        for (index, event) in events.iter().enumerate() {
            deadline += after(event.wait_ms);
            match receiver.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
                Ok(next) => {
                    self.model()?.observe(Fact::TakenOver(index))?;
                    return Ok(Some(next));
                }
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return Err("the hand has stopped".into()),
            }
            self.check(index)?;
            self.dispatch(&event.action, false)?;
        }
        Ok(None)
    }

    /// presses again soon after a release at the same point, timed as the user's double clicks.
    fn double(&mut self, at: (f64, f64), button: usize, count: u32) -> Result<bool, String> {
        let Some(last) = self.released.as_ref() else {
            return Ok(false);
        };
        let (elapsed, width) = (millis(last.at), last.width);
        if distance(last.point, at) > DOUBLE_PX || elapsed > DOUBLE_MS {
            return Ok(false);
        }
        let (_, up, second) = self.model()?.double_times(width)?;
        let timed = |wait_ms: f64, action: Action| Event { wait_ms, action };
        let wait = (up - elapsed).max(0.0);
        self.play(&[timed(wait, Action::Down { button, count })])?;
        self.keep_pressed(width, vec![timed(second, Action::Up { button, count })])
    }

    /// lets go: the rest of the click less the time the client already held it, after a drag the
    /// user's wait before a drop, or after a hold the user's reaction to its cue, which the client
    /// has just seen. a press a takeover already let go of sends nothing more.
    fn release(&mut self, at: (f64, f64)) -> Result<bool, String> {
        let Some(pressed) = self.pressed.take() else {
            self.button = None;
            return Ok(std::mem::take(&mut self.dropped));
        };
        let wait = if pressed.dragged {
            let moved = distance(self.here()?, pressed.at);
            Some(self.model()?.drag_times(moved, DROP_PX, DROP_PX)?.2)
        } else if millis(pressed.since) > CUED_HOLD_MS {
            Some(self.model()?.cue_reaction(false))
        } else {
            None
        };
        let width = pressed.width;
        self.let_go(pressed, wait)?;
        self.note_release(at, width);
        Ok(true)
    }

    /// plays the rest of a press's click, the button going up after `wait`, or after what is left
    /// of the click's own hold.
    fn let_go(&mut self, pressed: Pressed, wait: Option<f64>) -> Result<(), String> {
        let mut rest = pressed.rest;
        if pressed.dragged {
            rest.retain(|event| !matches!(event.action, Action::Move { .. }));
        }
        let up = |event: &&mut Event| matches!(event.action, Action::Up { .. });
        if let Some(up) = rest.iter_mut().find(up) {
            up.wait_ms = wait.unwrap_or((up.wait_ms - millis(pressed.since)).max(0.0));
        }
        self.play(&rest)
    }

    fn note_release(&mut self, point: (f64, f64), width: f64) {
        self.released = Some(Released {
            point,
            at: Instant::now(),
            width,
            page: self.page.as_ref().map(Page::name),
        });
    }

    /// moves with the button held, toward a small area at the point.
    fn carry(&mut self, at: (f64, f64)) -> Result<bool, String> {
        if let Some(pressed) = self.pressed.as_mut() {
            pressed.dragged = true;
        }
        let target = square(at, DROP_PX);
        let keys = Vec::new();
        let chunk = self.begin(Intent::Move { target, keys }, Pace::default())?;
        self.run_intent(chunk, Some(&Aim::point(at)))?;
        Ok(true)
    }

    /// turns the wheel in the pane under the point, moving into it first if the hand is outside.
    fn wheel(&mut self, at: (f64, f64), delta: f64) -> Result<bool, String> {
        let notches = match (delta / NOTCH_DELTA).round() as i32 {
            0 => delta.signum() as i32,
            notches => notches,
        };
        let aim = self.aim(at);
        let pane = Some(aim.element);
        let chunk = self.begin(Intent::Wheel { notches, pane }, Pace::default())?;
        self.run_intent(chunk, Some(&aim))?;
        Ok(true)
    }

    /// paces a key the client sent through the core's key stream, and sends what it returns,
    /// a mistake and its repair included.
    fn key(&mut self, params: &Value) -> Result<bool, String> {
        let down = match params["type"].as_str() {
            Some("keyDown" | "rawKeyDown") => true,
            Some("keyUp") => false,
            Some("char") => return Ok(std::mem::take(&mut self.typed)),
            _ => return Ok(false),
        };
        if !self.keyboard.apply(params, down) {
            return Ok(false);
        }
        self.typed = down;
        let idle = self.stepped.map_or(0.0, millis);
        let report = self.keyboard.report();
        let steps = self.model()?.key_report(&report, idle, false)?;
        let mut deadline = Instant::now();
        for (wait, report) in steps {
            deadline += after(wait);
            sleep_until(deadline);
            self.send_report(&report)?;
        }
        self.stepped = Some(Instant::now());
        self.played = Instant::now();
        Ok(true)
    }

    /// sends the page the difference between what it has and a report: keys up, then modifiers
    /// up and down, then keys down, as fingers move.
    fn send_report(&mut self, report: &[u8]) -> Result<(), String> {
        let (modifiers, pressed) = (report[0], &report[2..]);
        let named = |usage: u8, held: u8| keys::usage_name(usage, held & keys::SHIFT != 0);
        let mut actions = Vec::new();
        for usage in self.sent.iter().filter(|usage| !pressed.contains(usage)) {
            actions.extend(named(*usage, self.modifiers).map(Action::KeyUp));
        }
        for bit in (0..8).map(|at| 1u8 << at) {
            match (self.modifiers & bit != 0, modifiers & bit != 0) {
                (true, false) => actions.push(Action::KeyUp(keys::modifier_name(bit))),
                (false, true) => actions.push(Action::KeyDown(keys::modifier_name(bit))),
                _ => {}
            }
        }
        let new = |usage: &&u8| **usage != 0 && !self.sent.contains(usage);
        for usage in pressed.iter().filter(new) {
            actions.extend(named(*usage, modifiers).map(Action::KeyDown));
        }
        let held = |usage: &u8| *usage != 0;
        self.sent = pressed.iter().copied().filter(held).collect();
        let count = actions.len();
        for (index, action) in actions.iter().enumerate() {
            self.dispatch(action, index + 1 == count)?;
        }
        Ok(())
    }

    /// readies the focused field for typing as the user would: clicks it first unless the hand's
    /// last click was in it, and selects any text it holds with the select all chord, so typing
    /// replaces it. a client such as playwright focuses and selects with script, which no hand
    /// does.
    fn ready_field(&mut self) -> Result<(), String> {
        let expression = json!({"expression": FOCUSED, "returnByValue": true});
        let found = self.ask("Runtime.evaluate", expression)?["result"]["value"].clone();
        let value = |at: usize| found[at].as_f64();
        let (Some(x), Some(y), Some(width), Some(height), Some(length)) =
            (value(0), value(1), value(2), value(3), value(4))
        else {
            return Ok(());
        };
        let (x, y) = self.to_screen((x, y));
        let field = Target {
            x,
            y,
            width,
            height,
        };
        let page = self.page.as_ref().map(Page::name);
        let clicked = self
            .released
            .as_ref()
            .is_some_and(|last| last.page == page && inside(last.point, &field));
        if !clicked {
            self.click_field(field)?;
        }
        if length > 0.0 {
            let chord = Intent::Chord {
                keys: SELECT_ALL.iter().map(|key| key.to_string()).collect(),
            };
            let chunk = self.begin(chord, Pace::default())?;
            self.play(&chunk.events)?;
        }
        Ok(())
    }

    fn click_field(&mut self, field: Target) -> Result<(), String> {
        self.locate()?;
        let click = Intent::Click {
            target: field,
            button: 0,
            clicks: 1,
            keys: Vec::new(),
        };
        let chunk = self.begin(click, Pace::default())?;
        let aim = Aim {
            node: None,
            element: field,
            offset: (0.0, 0.0),
        };
        self.run_intent(chunk, Some(&aim))?;
        let here = self.here()?;
        self.note_release(here, field.width);
        Ok(())
    }

    /// types text a client inserts, as a person types it, ending with exactly that text.
    fn insert(&mut self, params: &Value) -> Result<bool, String> {
        let text = params["text"].as_str().unwrap_or_default().to_string();
        if text.is_empty() {
            return Ok(false);
        }
        self.ready_field()?;
        let typing = Intent::Type {
            text,
            terminal: false,
            mistakes: true,
        };
        let chunk = self.begin(typing, Pace::default())?;
        self.play(&chunk.events)?;
        Ok(true)
    }

    /// sends one action to the output, a move at the page's pixels, waiting for it to be taken
    /// when it is the last for now.
    fn dispatch(&mut self, action: &Action, wait: bool) -> Result<(), String> {
        let mut action = action.clone();
        match &mut action {
            Action::Move { x, y, .. } => {
                self.at = Some((*x, *y));
                (*x, *y) = self.to_page((*x, *y));
            }
            Action::Down { button, .. } => self.button = Some(*button),
            Action::Up { .. } => self.button = None,
            Action::KeyDown(name) => self.toggle(name, true),
            Action::KeyUp(name) => self.toggle(name, false),
            Action::Wheel { .. } => {}
            Action::Wait => return Ok(()),
        }
        let at = self.to_page(self.here()?);
        self.dispatched += 1;
        self.output.play(self.page.as_ref(), &action, at, wait)
    }

    fn toggle(&mut self, name: &str, down: bool) {
        if let Some(bit) = keys::named_bit(name) {
            self.modifiers = keys::toggled(self.modifiers, bit, down);
        }
    }
}
