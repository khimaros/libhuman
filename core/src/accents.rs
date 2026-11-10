//! the keys a person presses for a letter the keyboard lacks, by how the host composes accents.
//! a us keyboard has no key for an accented letter, so it takes a dead key, a compose key, or an
//! option chord, followed by the plain letter.

#[derive(Clone, Copy, PartialEq, Eq)]
enum Mark {
    Acute,
    Grave,
    Circumflex,
    Diaeresis,
    Tilde,
    Cedilla,
    Ring,
}

use Mark::{Acute, Cedilla, Circumflex, Diaeresis, Grave, Ring, Tilde};

// each accented latin letter by code point, its mark, and the plain letter under it
const LETTERS: [(u32, Mark, char); 50] = [
    (0xe1, Acute, 'a'),
    (0xe9, Acute, 'e'),
    (0xed, Acute, 'i'),
    (0xf3, Acute, 'o'),
    (0xfa, Acute, 'u'),
    (0xfd, Acute, 'y'),
    (0xc1, Acute, 'A'),
    (0xc9, Acute, 'E'),
    (0xcd, Acute, 'I'),
    (0xd3, Acute, 'O'),
    (0xda, Acute, 'U'),
    (0xdd, Acute, 'Y'),
    (0xe0, Grave, 'a'),
    (0xe8, Grave, 'e'),
    (0xec, Grave, 'i'),
    (0xf2, Grave, 'o'),
    (0xf9, Grave, 'u'),
    (0xc0, Grave, 'A'),
    (0xc8, Grave, 'E'),
    (0xcc, Grave, 'I'),
    (0xd2, Grave, 'O'),
    (0xd9, Grave, 'U'),
    (0xe2, Circumflex, 'a'),
    (0xea, Circumflex, 'e'),
    (0xee, Circumflex, 'i'),
    (0xf4, Circumflex, 'o'),
    (0xfb, Circumflex, 'u'),
    (0xc2, Circumflex, 'A'),
    (0xca, Circumflex, 'E'),
    (0xce, Circumflex, 'I'),
    (0xd4, Circumflex, 'O'),
    (0xdb, Circumflex, 'U'),
    (0xe4, Diaeresis, 'a'),
    (0xeb, Diaeresis, 'e'),
    (0xef, Diaeresis, 'i'),
    (0xf6, Diaeresis, 'o'),
    (0xfc, Diaeresis, 'u'),
    (0xff, Diaeresis, 'y'),
    (0xc4, Diaeresis, 'A'),
    (0xd6, Diaeresis, 'O'),
    (0xdc, Diaeresis, 'U'),
    (0xe3, Tilde, 'a'),
    (0xf1, Tilde, 'n'),
    (0xf5, Tilde, 'o'),
    (0xd1, Tilde, 'N'),
    (0xd5, Tilde, 'O'),
    (0xe7, Cedilla, 'c'),
    (0xc7, Cedilla, 'C'),
    (0xe5, Ring, 'a'),
    (0xc5, Ring, 'A'),
];

/// one press that makes part of a letter: a key alone, or a key tapped with a modifier held.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum Press {
    Key(String),
    Chord(String, String),
}

/// returns whether a typed key is one a us keyboard has.
pub(crate) fn on_keyboard(key: &str) -> bool {
    let mut letters = key.chars();
    match (letters.next(), letters.next()) {
        (Some(letter), None) => letter.is_ascii(),
        _ => true,
    }
}

fn key(name: &str) -> Press {
    Press::Key(name.to_string())
}

fn option(name: &str) -> Press {
    Press::Chord("Alt".to_string(), name.to_string())
}

/// returns the presses that make a letter on a host composing accents this way, or nothing when
/// it has no way to, and the letter goes as one key.
pub(crate) fn presses(accents: &str, letter: char) -> Option<Vec<Press>> {
    let &(_, mark, plain) = LETTERS
        .iter()
        .find(|(code, _, _)| *code == u32::from(letter))?;
    let base = key(&plain.to_string());
    let dead = |name: &str| Some(vec![key(name), base.clone()]);
    match (accents, mark) {
        ("dead", Acute | Cedilla) => dead("'"),
        ("dead", Grave) => dead("`"),
        ("dead", Circumflex) => dead("^"),
        ("dead", Diaeresis) => dead("\""),
        ("dead", Tilde) => dead("~"),
        ("compose", _) => {
            let symbol = match mark {
                Acute => "'",
                Grave => "`",
                Circumflex => "^",
                Diaeresis => "\"",
                Tilde => "~",
                Cedilla => ",",
                Ring => "o",
            };
            Some(vec![key("Compose"), key(symbol), base])
        }
        ("option", Cedilla | Ring) => Some(vec![option(&plain.to_string())]),
        ("option", _) => {
            let chord = match mark {
                Acute => "e",
                Grave => "`",
                Circumflex => "i",
                Diaeresis => "u",
                _ => "n",
            };
            Some(vec![option(chord), base])
        }
        _ => None,
    }
}
