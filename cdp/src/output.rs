//! where the hand's input goes. the hand plays every page through one output, which a host can
//! replace, such as with real X events, so a browser and the host's own tools share one pointer.

use crate::keys;
use crate::relay::Shared;
use human::Action;
use serde_json::{Value, json};
use std::sync::Arc;

pub(crate) const MOUSE: &str = "Input.dispatchMouseEvent";
pub(crate) const KEY: &str = "Input.dispatchKeyEvent";
pub(crate) const BUTTONS: [&str; 3] = ["left", "middle", "right"];
const BUTTON_BITS: [u64; 3] = [1, 4, 2];
const NOTCH_DELTA: f64 = 100.0;
const NO_SCREEN: &str = "the devtools output plays only on pages";

/// the page session input is for: where to ask the browser about it, and which target it is, for
/// an output that finds its window.
#[derive(Clone)]
pub struct Page {
    shared: Arc<Shared>,
    pub session: Option<String>,
    pub target: Option<String>,
}

impl Page {
    pub(crate) fn new(shared: Arc<Shared>, session: Option<String>) -> Self {
        let target = shared.target(session.as_deref());
        Self {
            shared,
            session,
            target,
        }
    }

    /// sends the browser a command for this page and returns its result.
    pub fn ask(&self, method: &str, params: Value) -> Result<Value, String> {
        self.shared.ask(self.session.as_deref(), method, params)
    }

    /// sends the browser a command for this page without waiting for its answer.
    pub fn tell(&self, method: &str, params: Value) {
        self.shared.tell(self.session.as_deref(), method, params);
    }

    pub(crate) fn reply(&self, request: &Value, result: Result<Value, String>) {
        self.shared.reply(request, result);
    }

    /// returns what names this page, the same for every command sent to it.
    pub fn name(&self) -> String {
        let session = self.session.as_deref().unwrap_or_default();
        self.target.clone().unwrap_or_else(|| session.to_string())
    }
}

/// the screen as a page sees it, in the page's pixels: where its top left corner is from the
/// page's, and its size. the hand keeps its paths on it.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Frame {
    pub left: f64,
    pub top: f64,
    pub width: f64,
    pub height: f64,
}

/// plays the hand's actions. every point is in the page's own pixels, or in the screen's for a
/// host's own gesture, which comes with no page.
pub trait Output: Send {
    /// returns the screen as the page sees it, or the screen itself.
    fn frame(&mut self, page: Option<&Page>) -> Result<Frame, String>;

    /// plays one action with the pointer `at`, which a move has just reached. `wait` asks to
    /// return only once it has been taken.
    fn play(
        &mut self,
        page: Option<&Page>,
        action: &Action,
        at: (f64, f64),
        wait: bool,
    ) -> Result<(), String>;

    /// returns where the pointer really is, if this output can tell. one that is not where the
    /// hand left it was moved by someone else, and the hand goes on from there.
    fn pointer(&mut self, _page: Option<&Page>) -> Option<(f64, f64)> {
        None
    }

    /// brings a page forward when input goes to it after another.
    fn raise(&mut self, _page: &Page) -> Result<(), String> {
        Ok(())
    }

    /// returns whether a person has taken over, which a host that sees its viewers' input can tell
    /// before the pointer moves, or when they only type. the hand asks before every event, and
    /// stops there, as it does for a pointer someone else moved.
    fn taken_over(&mut self) -> bool {
        false
    }
}

/// returns the screen as a page's own viewport, for an output whose pointer lives in the page.
pub fn viewport(page: &Page) -> Result<Frame, String> {
    let expression = json!({"expression": "[innerWidth, innerHeight]", "returnByValue": true});
    let size = page.ask("Runtime.evaluate", expression)?["result"]["value"].clone();
    let side = |at: usize| size[at].as_f64().ok_or("the page has no size");
    Ok(Frame {
        left: 0.0,
        top: 0.0,
        width: side(0)?,
        height: side(1)?,
    })
}

/// the devtools protocol's own input commands, which put a pointer in each page that nothing else
/// moves, so it is always exactly where it was sent. it has no screen of its own to play on.
#[derive(Default)]
pub struct Cdp {
    button: Option<usize>,
    buttons: u64,
    modifiers: u8,
}

impl Output for Cdp {
    fn frame(&mut self, page: Option<&Page>) -> Result<Frame, String> {
        viewport(page.ok_or(NO_SCREEN)?)
    }

    fn play(
        &mut self,
        page: Option<&Page>,
        action: &Action,
        at: (f64, f64),
        wait: bool,
    ) -> Result<(), String> {
        let page = page.ok_or(NO_SCREEN)?;
        let (method, params) = match action {
            Action::Move { .. } => (MOUSE, self.mouse("mouseMoved", at, self.button, 0)),
            Action::Down { button, count } => {
                let button = (*button).min(BUTTONS.len() - 1);
                (self.button, self.buttons) = (Some(button), self.buttons | BUTTON_BITS[button]);
                (MOUSE, self.mouse("mousePressed", at, Some(button), *count))
            }
            Action::Up { button, count } => {
                let button = (*button).min(BUTTONS.len() - 1);
                (self.button, self.buttons) = (None, self.buttons & !BUTTON_BITS[button]);
                (MOUSE, self.mouse("mouseReleased", at, Some(button), *count))
            }
            Action::Wheel { notches } => {
                let mut params = self.mouse("mouseWheel", at, None, 0);
                params["deltaX"] = json!(0);
                params["deltaY"] = json!(f64::from(*notches) * NOTCH_DELTA);
                (MOUSE, params)
            }
            Action::KeyDown(name) | Action::KeyUp(name) => {
                let down = matches!(action, Action::KeyDown(_));
                if let Some(bit) = keys::named_bit(name) {
                    self.modifiers = keys::toggled(self.modifiers, bit, down);
                }
                (KEY, keys::event(name, down, self.modifiers))
            }
            Action::Wait => return Ok(()),
        };
        if wait {
            return page.ask(method, params).map(drop);
        }
        page.tell(method, params);
        Ok(())
    }
}

impl Cdp {
    fn mouse(&self, kind: &str, at: (f64, f64), button: Option<usize>, count: u32) -> Value {
        let button = button.map_or("none", |button| BUTTONS[button]);
        json!({"type": kind, "x": at.0, "y": at.1, "button": button, "buttons": self.buttons,
            "clickCount": count, "modifiers": keys::event_modifiers(self.modifiers)})
    }
}
