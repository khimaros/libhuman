//! an output that plays the hand as X events through the XTEST extension, on the display's one
//! pointer and keyboard, so a page gets them as it would from a person's mouse and keys. the few
//! requests it needs are written by hand, as the websocket is, so it needs no X library.

use crate::output::{Frame, Output, Page};
use human::Action;
use serde_json::json;
use std::collections::HashMap;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;

const SOCKETS: &str = "/tmp/.X11-unix/X";
const COOKIE: &[u8] = b"MIT-MAGIC-COOKIE-1";
const FAMILY_LOCAL: u16 = 256;
const FAMILY_WILD: u16 = 65535;
const PROTOCOL: u16 = 11;
const QUERY_POINTER: u8 = 38;
const GET_INPUT_FOCUS: u8 = 43;
const QUERY_EXTENSION: u8 = 98;
const GET_KEYBOARD_MAPPING: u8 = 101;
const FAKE_INPUT: u8 = 2;
const KEY_PRESS: u8 = 2;
const KEY_RELEASE: u8 = 3;
const BUTTON_PRESS: u8 = 4;
const BUTTON_RELEASE: u8 = 5;
const MOTION: u8 = 6;
// X buttons by the core's numbering, left, middle, and right, and the wheel's two directions
const BUTTONS: [u8; 3] = [1, 2, 3];
const WHEEL_UP: u8 = 4;
const WHEEL_DOWN: u8 = 5;
const REPLY: u8 = 1;
const ERROR: u8 = 0;
// keysyms of the named keys the hand types. a printable character's keysym is its code point
const NAMED: [(&str, u32); 22] = [
    ("Enter", 0xff0d),
    ("Tab", 0xff09),
    ("Backspace", 0xff08),
    ("Escape", 0xff1b),
    ("Delete", 0xffff),
    ("Insert", 0xff63),
    ("Home", 0xff50),
    ("End", 0xff57),
    ("PageUp", 0xff55),
    ("PageDown", 0xff56),
    ("ArrowLeft", 0xff51),
    ("ArrowUp", 0xff52),
    ("ArrowRight", 0xff53),
    ("ArrowDown", 0xff54),
    ("Shift", 0xffe1),
    ("Control", 0xffe3),
    ("Alt", 0xffe9),
    ("Meta", 0xffeb),
    ("Space", 0x20),
    ("CapsLock", 0xffe5),
    ("ContextMenu", 0xff67),
    ("Pause", 0xff13),
];
const FIRST_FUNCTION_KEY: u32 = 0xffbe;
const UNICODE_KEYSYMS: u32 = 0x0100_0000;
// the page's corner on screen and its scale, from where the browser says its window and viewport are
const PLACE: &str =
    "[screenX, screenY, outerWidth - innerWidth, outerHeight - innerHeight, devicePixelRatio]";

fn pad(size: usize) -> usize {
    (4 - size % 4) % 4
}

fn word(data: &[u8], at: usize) -> u16 {
    u16::from_le_bytes([data[at], data[at + 1]])
}

fn long(data: &[u8], at: usize) -> u32 {
    u32::from_le_bytes([data[at], data[at + 1], data[at + 2], data[at + 3]])
}

/// where a page's pixels sit on the screen: its corner in screen pixels, and how many screen
/// pixels each of its pixels covers.
#[derive(Clone, Copy)]
struct Place {
    left: f64,
    top: f64,
    scale: f64,
}

/// one connection to an X display, with the XTEST extension, and where each page last was.
pub struct X11 {
    stream: UnixStream,
    root: u32,
    size: (f64, f64),
    xtest: u8,
    keycodes: HashMap<u32, u8>,
    places: HashMap<String, Place>,
}

/// returns the display number from a name such as `:88` or `:88.0`. only local displays connect.
fn display_number(display: &str) -> Result<&str, String> {
    let rest = display.strip_prefix(':').ok_or(format!(
        "{display}: only a local display such as :0 connects"
    ))?;
    Ok(rest.split('.').next().unwrap_or(rest))
}

fn read_chunk(data: &[u8], at: &mut usize) -> Option<Vec<u8>> {
    let size = usize::from(u16::from_be_bytes([*data.get(*at)?, *data.get(*at + 1)?]));
    let chunk = data.get(*at + 2..*at + 2 + size)?.to_vec();
    *at += 2 + size;
    Some(chunk)
}

/// returns the cookie that lets this user's clients onto a display, from the X authority file,
/// or nothing for a display that asks none.
fn cookie(number: &str) -> Option<Vec<u8>> {
    let path = std::env::var_os("XAUTHORITY")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".Xauthority")))?;
    let data = std::fs::read(path).ok()?;
    let mut at = 0;
    while at + 2 <= data.len() {
        let family = u16::from_be_bytes([data[at], data[at + 1]]);
        at += 2;
        let _address = read_chunk(&data, &mut at)?;
        let display = read_chunk(&data, &mut at)?;
        let name = read_chunk(&data, &mut at)?;
        let secret = read_chunk(&data, &mut at)?;
        let local = family == FAMILY_LOCAL || family == FAMILY_WILD;
        let ours = display.is_empty() || display == number.as_bytes();
        if local && ours && name == COOKIE {
            return Some(secret);
        }
    }
    None
}

impl X11 {
    /// connects to a local display and readies XTEST and the keyboard's map.
    pub fn connect(display: &str) -> Result<Self, String> {
        let number = display_number(display)?;
        let mut stream = UnixStream::connect(format!("{SOCKETS}{number}"))
            .map_err(|error| format!("{display}: {error}"))?;
        let setup = handshake(&mut stream, cookie(number).as_deref())?;
        let vendor = usize::from(word(&setup, 16));
        let screen = 32 + vendor + pad(vendor) + 8 * usize::from(setup[21]);
        let (first, last) = (setup[26], setup[27]);
        let mut x11 = Self {
            stream,
            root: long(&setup, screen),
            size: (
                f64::from(word(&setup, screen + 20)),
                f64::from(word(&setup, screen + 22)),
            ),
            xtest: 0,
            keycodes: HashMap::new(),
            places: HashMap::new(),
        };
        x11.xtest = x11.extension("XTEST")?;
        x11.keycodes = x11.keyboard(first, last)?;
        Ok(x11)
    }

    fn send(&mut self, request: &[u8]) -> Result<(), String> {
        self.stream
            .write_all(request)
            .map_err(|error| error.to_string())
    }

    /// returns the next reply, passing over any events, or the error the server sent instead.
    fn reply(&mut self) -> Result<Vec<u8>, String> {
        loop {
            let mut head = vec![0u8; 32];
            self.stream
                .read_exact(&mut head)
                .map_err(|error| error.to_string())?;
            match head[0] {
                ERROR => return Err(format!("the X server answered error {}", head[1])),
                REPLY => {
                    let mut rest = vec![0u8; long(&head, 4) as usize * 4];
                    self.stream
                        .read_exact(&mut rest)
                        .map_err(|error| error.to_string())?;
                    head.extend(rest);
                    return Ok(head);
                }
                _ => {}
            }
        }
    }

    fn extension(&mut self, name: &str) -> Result<u8, String> {
        let length = (8 + name.len() + pad(name.len())) / 4;
        let mut request = vec![QUERY_EXTENSION, 0];
        request.extend((length as u16).to_le_bytes());
        request.extend((name.len() as u16).to_le_bytes());
        request.extend([0, 0]);
        request.extend(name.as_bytes());
        request.resize(length * 4, 0);
        self.send(&request)?;
        let reply = self.reply()?;
        match reply[8] {
            0 => Err(format!("the display has no {name} extension")),
            _ => Ok(reply[9]),
        }
    }

    /// returns the key for each keysym, from the lowest column it shows up in, so a plain key is
    /// found before one that needs another group.
    fn keyboard(&mut self, first: u8, last: u8) -> Result<HashMap<u32, u8>, String> {
        let count = last - first + 1;
        self.send(&[GET_KEYBOARD_MAPPING, 0, 2, 0, first, count, 0, 0])?;
        let reply = self.reply()?;
        let per = usize::from(reply[1]);
        let mut keycodes = HashMap::new();
        for column in 0..per {
            for index in 0..usize::from(count) {
                let keysym = long(&reply, 32 + (index * per + column) * 4);
                if keysym != 0 {
                    keycodes.entry(keysym).or_insert(first + index as u8);
                }
            }
        }
        Ok(keycodes)
    }

    /// sends one input event as if from a device, a motion to `at` on the screen.
    fn fake(&mut self, kind: u8, detail: u8, at: (i16, i16)) -> Result<(), String> {
        let mut request = vec![self.xtest, FAKE_INPUT];
        request.extend(9u16.to_le_bytes());
        request.extend([kind, detail, 0, 0]);
        request.extend(0u32.to_le_bytes());
        request.extend(self.root.to_le_bytes());
        request.extend([0; 8]);
        request.extend(at.0.to_le_bytes());
        request.extend(at.1.to_le_bytes());
        request.extend([0; 8]);
        self.send(&request)
    }

    /// waits until the server has taken everything sent so far.
    fn sync(&mut self) -> Result<(), String> {
        self.send(&[GET_INPUT_FOCUS, 0, 1, 0])?;
        self.reply().map(drop)
    }

    /// returns where a page sits on screen, or the screen itself for no page.
    fn place(&self, page: Option<&Page>) -> Place {
        let screen = Place {
            left: 0.0,
            top: 0.0,
            scale: 1.0,
        };
        let found = page.and_then(|page| self.places.get(&page.name()));
        found.copied().unwrap_or(screen)
    }

    fn key(&mut self, name: &str, down: bool) -> Result<(), String> {
        let Some(keycode) = keysym(name)
            .and_then(|keysym| self.keycodes.get(&keysym))
            .copied()
        else {
            return Ok(());
        };
        self.fake([KEY_RELEASE, KEY_PRESS][usize::from(down)], keycode, (0, 0))
    }
}

/// opens a connection, with the cookie if there is one, and returns the server's setup.
fn handshake(stream: &mut UnixStream, cookie: Option<&[u8]>) -> Result<Vec<u8>, String> {
    let (name, secret) = cookie.map_or((&[][..], &[][..]), |secret| (COOKIE, secret));
    let mut request = vec![b'l', 0];
    request.extend(PROTOCOL.to_le_bytes());
    request.extend(0u16.to_le_bytes());
    request.extend((name.len() as u16).to_le_bytes());
    request.extend((secret.len() as u16).to_le_bytes());
    request.extend([0, 0]);
    for part in [name, secret] {
        request.extend(part);
        request.extend(vec![0; pad(part.len())]);
    }
    let io = |error: std::io::Error| error.to_string();
    stream.write_all(&request).map_err(io)?;
    let mut head = [0u8; 8];
    stream.read_exact(&mut head).map_err(io)?;
    let mut setup = vec![0u8; usize::from(word(&head, 6)) * 4];
    stream.read_exact(&mut setup).map_err(io)?;
    match head[0] {
        REPLY => Ok(setup),
        _ => Err(format!(
            "the X server refused the connection: {}",
            String::from_utf8_lossy(&setup[..usize::from(head[1]).min(setup.len())])
        )),
    }
}

/// returns the keysym of a key the hand names.
fn keysym(name: &str) -> Option<u32> {
    if let Some((_, keysym)) = NAMED.iter().find(|(named, _)| *named == name) {
        return Some(*keysym);
    }
    if let Some(number) = name
        .strip_prefix('F')
        .and_then(|rest| rest.parse::<u32>().ok())
    {
        return Some(FIRST_FUNCTION_KEY + number - 1);
    }
    let mut letters = name.chars();
    let (Some(letter), None) = (letters.next(), letters.next()) else {
        return None;
    };
    let point = u32::from(letter);
    Some(match point {
        0x20..=0x7e | 0xa0..=0xff => point,
        _ => UNICODE_KEYSYMS + point,
    })
}

impl Output for X11 {
    /// finds the page on screen from its window, and returns the screen in the page's pixels, or
    /// the screen itself for a gesture of the host's.
    fn frame(&mut self, page: Option<&Page>) -> Result<Frame, String> {
        let Some(page) = page else {
            let (width, height) = self.size;
            return Ok(Frame {
                width,
                height,
                ..Frame::default()
            });
        };
        let expression = json!({"expression": PLACE, "returnByValue": true});
        let found = page.ask("Runtime.evaluate", expression)?["result"]["value"].clone();
        let value = |at: usize| found[at].as_f64().ok_or("the page has no place");
        let (border, chrome, scale) =
            (value(2)? / 2.0, value(3)?, value(4)?.max(f64::MIN_POSITIVE));
        let place = Place {
            left: (value(0)? + border) * scale,
            top: (value(1)? + chrome - border) * scale,
            scale,
        };
        self.places.insert(page.name(), place);
        Ok(Frame {
            left: -place.left / scale,
            top: -place.top / scale,
            width: self.size.0 / scale,
            height: self.size.1 / scale,
        })
    }

    fn play(
        &mut self,
        page: Option<&Page>,
        action: &Action,
        _at: (f64, f64),
        wait: bool,
    ) -> Result<(), String> {
        match action {
            Action::Move { x, y, .. } => {
                let place = self.place(page);
                let on = |at: f64, corner: f64| (corner + at * place.scale).round() as i16;
                self.fake(MOTION, 0, (on(*x, place.left), on(*y, place.top)))?;
            }
            Action::Down { button, .. } => {
                self.fake(BUTTON_PRESS, BUTTONS[(*button).min(2)], (0, 0))?
            }
            Action::Up { button, .. } => {
                self.fake(BUTTON_RELEASE, BUTTONS[(*button).min(2)], (0, 0))?
            }
            Action::Wheel { notches } => {
                let button = if *notches > 0 { WHEEL_DOWN } else { WHEEL_UP };
                for _ in 0..notches.unsigned_abs() {
                    self.fake(BUTTON_PRESS, button, (0, 0))?;
                    self.fake(BUTTON_RELEASE, button, (0, 0))?;
                }
            }
            Action::KeyDown(name) => self.key(name, true)?,
            Action::KeyUp(name) => self.key(name, false)?,
            Action::Wait => {}
        }
        if wait { self.sync() } else { Ok(()) }
    }

    fn pointer(&mut self, page: Option<&Page>) -> Option<(f64, f64)> {
        let mut request = vec![QUERY_POINTER, 0];
        request.extend(2u16.to_le_bytes());
        request.extend(self.root.to_le_bytes());
        self.send(&request).ok()?;
        let reply = self.reply().ok()?;
        let at = |offset: usize| f64::from(i16::from_le_bytes([reply[offset], reply[offset + 1]]));
        let place = self.place(page);
        Some((
            (at(16) - place.left) / place.scale,
            (at(18) - place.top) / place.scale,
        ))
    }

    /// shows the page's tab. raising its window is the window manager's, which a bare display
    /// such as Xvfb lacks.
    fn raise(&mut self, page: &Page) -> Result<(), String> {
        page.ask("Page.bringToFront", json!({})).map(drop)
    }
}
