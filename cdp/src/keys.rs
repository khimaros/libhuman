//! keys three ways: the devtools key events a page is sent, the HID reports the core's key stream
//! paces, and the names its intents type. the layout is US, as the key stream's is.

use serde_json::{Value, json};
use std::sync::OnceLock;

pub const SHIFT: u8 = 0x22;
const LEFT_SHIFT: u8 = 0x02;
const COMMANDS: u8 = 0xdd;
const REPORT_KEYS: usize = 6;
const USAGE_A: u8 = 0x04;
const LETTERS: u8 = 26;
const VK_A: u32 = 65;
// the modifiers in HID bit order, left hand first, with their virtual key codes and the bit each
// has in a devtools event
const MODIFIERS: [(&str, u32, u64); 4] = [
    ("Control", 17, 2),
    ("Shift", 16, 8),
    ("Alt", 18, 1),
    ("Meta", 91, 4),
];
// every other key a report can hold: usage, code, key unshifted and shifted, virtual key code
const OTHERS: [(u8, &str, &str, &str, u32); 48] = [
    (0x1e, "Digit1", "1", "!", 49),
    (0x1f, "Digit2", "2", "@", 50),
    (0x20, "Digit3", "3", "#", 51),
    (0x21, "Digit4", "4", "$", 52),
    (0x22, "Digit5", "5", "%", 53),
    (0x23, "Digit6", "6", "^", 54),
    (0x24, "Digit7", "7", "&", 55),
    (0x25, "Digit8", "8", "*", 56),
    (0x26, "Digit9", "9", "(", 57),
    (0x27, "Digit0", "0", ")", 48),
    (0x28, "Enter", "Enter", "Enter", 13),
    (0x29, "Escape", "Escape", "Escape", 27),
    (0x2a, "Backspace", "Backspace", "Backspace", 8),
    (0x2b, "Tab", "Tab", "Tab", 9),
    (0x2c, "Space", " ", " ", 32),
    (0x2d, "Minus", "-", "_", 189),
    (0x2e, "Equal", "=", "+", 187),
    (0x2f, "BracketLeft", "[", "{", 219),
    (0x30, "BracketRight", "]", "}", 221),
    (0x31, "Backslash", "\\", "|", 220),
    (0x33, "Semicolon", ";", ":", 186),
    (0x34, "Quote", "'", "\"", 222),
    (0x35, "Backquote", "`", "~", 192),
    (0x36, "Comma", ",", "<", 188),
    (0x37, "Period", ".", ">", 190),
    (0x38, "Slash", "/", "?", 191),
    (0x3a, "F1", "F1", "F1", 112),
    (0x3b, "F2", "F2", "F2", 113),
    (0x3c, "F3", "F3", "F3", 114),
    (0x3d, "F4", "F4", "F4", 115),
    (0x3e, "F5", "F5", "F5", 116),
    (0x3f, "F6", "F6", "F6", 117),
    (0x40, "F7", "F7", "F7", 118),
    (0x41, "F8", "F8", "F8", 119),
    (0x42, "F9", "F9", "F9", 120),
    (0x43, "F10", "F10", "F10", 121),
    (0x44, "F11", "F11", "F11", 122),
    (0x45, "F12", "F12", "F12", 123),
    (0x49, "Insert", "Insert", "Insert", 45),
    (0x4a, "Home", "Home", "Home", 36),
    (0x4b, "PageUp", "PageUp", "PageUp", 33),
    (0x4c, "Delete", "Delete", "Delete", 46),
    (0x4d, "End", "End", "End", 35),
    (0x4e, "PageDown", "PageDown", "PageDown", 34),
    (0x4f, "ArrowRight", "ArrowRight", "ArrowRight", 39),
    (0x50, "ArrowLeft", "ArrowLeft", "ArrowLeft", 37),
    (0x51, "ArrowDown", "ArrowDown", "ArrowDown", 40),
    (0x52, "ArrowUp", "ArrowUp", "ArrowUp", 38),
];

struct Def {
    usage: u8,
    code: String,
    plain: String,
    shifted: String,
    vk: u32,
}

fn defs() -> &'static [Def] {
    static DEFS: OnceLock<Vec<Def>> = OnceLock::new();
    DEFS.get_or_init(|| {
        let letters = (0..LETTERS).map(|at| {
            let letter = char::from(b'a' + at);
            Def {
                usage: USAGE_A + at,
                code: format!("Key{}", letter.to_ascii_uppercase()),
                plain: letter.to_string(),
                shifted: letter.to_ascii_uppercase().to_string(),
                vk: VK_A + u32::from(at),
            }
        });
        let others = OTHERS.iter().map(|&(usage, code, plain, shifted, vk)| Def {
            usage,
            code: code.into(),
            plain: plain.into(),
            shifted: shifted.into(),
            vk,
        });
        letters.chain(others).collect()
    })
}

/// returns the HID bit of a modifier key, by its code or its name.
fn modifier_bit(code: &str, key: &str) -> Option<u8> {
    let at = MODIFIERS
        .iter()
        .position(|(name, _, _)| code.starts_with(name) || key == *name)?;
    Some(if code.ends_with("Right") { 0x10 } else { 1 } << at)
}

/// returns the bits a devtools event gives for the modifiers held in a HID modifier byte.
pub fn event_modifiers(held: u8) -> u64 {
    (0..MODIFIERS.len())
        .filter(|at| held & (0x11 << at) != 0)
        .map(|at| MODIFIERS[at].2)
        .sum()
}

/// returns the names of the modifiers a devtools bitmask holds that a HID byte does not.
pub fn missing(event: u64, held: u8) -> Vec<String> {
    (0..MODIFIERS.len())
        .filter(|at| event & MODIFIERS[*at].2 != 0 && held & (0x11 << at) == 0)
        .map(|at| MODIFIERS[at].0.to_string())
        .collect()
}

/// returns the HID bit a modifier name holds, or nothing for any other key.
pub fn named_bit(name: &str) -> Option<u8> {
    modifier_bit("", name)
}

/// returns the name of the modifier a HID bit holds, either hand.
pub fn modifier_name(bit: u8) -> String {
    let (name, _, _) = MODIFIERS[bit.trailing_zeros() as usize % MODIFIERS.len()];
    name.to_string()
}

/// returns a HID modifier byte with one bit set or cleared.
pub fn toggled(held: u8, bit: u8, down: bool) -> u8 {
    if down { held | bit } else { held & !bit }
}

fn find(key: &str) -> Option<&'static Def> {
    defs()
        .iter()
        .find(|def| def.plain == key || def.shifted == key)
}

/// returns the name a usage types, shifted or not.
pub fn usage_name(usage: u8, shifted: bool) -> Option<String> {
    let def = defs().iter().find(|def| def.usage == usage)?;
    Some(if shifted { &def.shifted } else { &def.plain }.clone())
}

/// returns the devtools event for a named key going down or up, given the modifiers held.
/// a character with no key of its own still arrives as text.
pub fn event(name: &str, down: bool, held: u8) -> Value {
    let (code, vk, mut text) = match MODIFIERS.iter().find(|(modifier, _, _)| *modifier == name) {
        Some((modifier, vk, _)) => (format!("{modifier}Left"), *vk, None),
        None => match find(name) {
            Some(def) => (def.code.clone(), def.vk, typed(name)),
            None => (String::new(), 0, typed(name)),
        },
    };
    if held & COMMANDS != 0 {
        text = None;
    }
    let kind = match (down, &text) {
        (false, _) => "keyUp",
        (true, Some(_)) => "keyDown",
        (true, None) => "rawKeyDown",
    };
    let mut params = json!({"type": kind, "key": name, "code": code, "windowsVirtualKeyCode": vk,
        "nativeVirtualKeyCode": vk, "modifiers": event_modifiers(held)});
    if let Some(text) = text {
        params["text"] = json!(text);
        params["unmodifiedText"] = json!(text);
    }
    params
}

fn typed(name: &str) -> Option<String> {
    match name {
        "Enter" => Some("\r".into()),
        _ if name.chars().count() == 1 => Some(name.into()),
        _ => None,
    }
}

/// what a client holds down, as the key stream sees it. a client sends a capital without shift,
/// as a layout does, so shift is held for it here, as a hand would hold it.
#[derive(Default)]
pub struct Keyboard {
    modifiers: u8,
    keys: Vec<u8>,
    implied: Vec<u8>,
}

impl Keyboard {
    /// takes a key a client sent going down or up, and returns false for one a report cannot hold.
    pub fn apply(&mut self, params: &Value, down: bool) -> bool {
        let code = params["code"].as_str().unwrap_or_default();
        let key = params["key"].as_str().unwrap_or_default();
        if let Some(bit) = modifier_bit(code, key) {
            self.modifiers = toggled(self.modifiers, bit, down);
            return true;
        }
        let found = defs().iter().find(|def| def.code == code);
        let Some(def) = found.or_else(|| find(key)) else {
            return false;
        };
        let usage = def.usage;
        if !down {
            self.keys.retain(|held| *held != usage);
            self.implied.retain(|held| *held != usage);
        } else if !self.keys.contains(&usage) && self.keys.len() < REPORT_KEYS {
            self.keys.push(usage);
            if key == def.shifted && def.shifted != def.plain && self.modifiers & SHIFT == 0 {
                self.implied.push(usage);
            }
        }
        true
    }

    /// returns the boot report of what is held: modifiers, a reserved byte, and six keys.
    pub fn report(&self) -> Vec<u8> {
        let shift = LEFT_SHIFT * u8::from(!self.implied.is_empty());
        let mut report = vec![self.modifiers | shift, 0];
        report.extend(&self.keys);
        report.resize(2 + REPORT_KEYS, 0);
        report
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_capital_holds_shift_until_its_key_comes_up() {
        let mut keyboard = Keyboard::default();
        assert!(keyboard.apply(&json!({"code": "KeyH", "key": "H"}), true));
        assert_eq!(keyboard.report()[..3], [LEFT_SHIFT, 0, 0x0b]);
        keyboard.apply(&json!({"code": "KeyH", "key": "H"}), false);
        assert_eq!(keyboard.report()[..3], [0, 0, 0]);
    }

    #[test]
    fn a_held_modifier_shows_in_events_and_takes_text_away() {
        assert_eq!(event_modifiers(0x01), 2);
        assert_eq!(event("a", true, 0x01)["type"], "rawKeyDown");
        assert_eq!(event("a", true, 0)["text"], "a");
        assert_eq!(missing(2 | 8, 0x02), vec!["Control".to_string()]);
    }
}
