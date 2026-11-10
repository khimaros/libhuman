//! the websocket framing of rfc 6455 at both ends: the proxy serves its client and is a client of
//! the browser. only what the devtools protocol uses: text messages, ping, pong, and close.

use std::io::{self, Read, Write};
use std::net::TcpStream;
use std::time::{SystemTime, UNIX_EPOCH};

const GUID: &str = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const FIN: u8 = 0x80;
const MASKED: u8 = 0x80;
const OPCODE: u8 = 0x0f;
const LENGTH: u8 = 0x7f;
const OP_TEXT: u8 = 0x1;
const OP_CLOSE: u8 = 0x8;
const OP_PING: u8 = 0x9;
const OP_PONG: u8 = 0xa;
const LEN_16: u8 = 126;
const LEN_64: u8 = 127;
// screenshots and traces run to tens of megabytes, and nothing the browser sends comes near this
const MAX_MESSAGE: u64 = 1 << 30;
const KEY_BYTES: usize = 16;
const SHA1_START: [u32; 5] = [
    0x6745_2301,
    0xEFCD_AB89,
    0x98BA_DCFE,
    0x1032_5476,
    0xC3D2_E1F0,
];
const SHA1_ROUNDS: [u32; 4] = [0x5A82_7999, 0x6ED9_EBA1, 0x8F1B_BCDC, 0xCA62_C1D6];

/// returns the sha1 digest of some bytes, which the handshake needs and nothing else does.
fn sha1(data: &[u8]) -> [u8; 20] {
    let mut message = data.to_vec();
    message.push(0x80);
    while message.len() % 64 != 56 {
        message.push(0);
    }
    message.extend((data.len() as u64 * 8).to_be_bytes());
    let mut state = SHA1_START;
    for block in message.chunks(64) {
        let mut words = [0u32; 80];
        for (word, bytes) in words.iter_mut().zip(block.chunks(4)) {
            *word = u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
        }
        for at in 16..80 {
            let mixed = words[at - 3] ^ words[at - 8] ^ words[at - 14] ^ words[at - 16];
            words[at] = mixed.rotate_left(1);
        }
        let [mut a, mut b, mut c, mut d, mut e] = state;
        for (round, word) in words.iter().enumerate() {
            let mix = match round / 20 {
                0 => (b & c) | (!b & d),
                2 => (b & c) | (b & d) | (c & d),
                _ => b ^ c ^ d,
            };
            let constant = SHA1_ROUNDS[round / 20];
            let next = a.rotate_left(5).wrapping_add(mix).wrapping_add(e);
            let next = next.wrapping_add(constant).wrapping_add(*word);
            (e, d, c, b, a) = (d, c, b.rotate_left(30), a, next);
        }
        for (slot, add) in state.iter_mut().zip([a, b, c, d, e]) {
            *slot = slot.wrapping_add(add);
        }
    }
    let mut digest = [0u8; 20];
    for (bytes, word) in digest.chunks_mut(4).zip(state) {
        bytes.copy_from_slice(&word.to_be_bytes());
    }
    digest
}

fn base64(data: &[u8]) -> String {
    let mut out = String::new();
    for chunk in data.chunks(3) {
        let byte = |at: usize| u32::from(chunk.get(at).copied().unwrap_or(0));
        let bits = (byte(0) << 16) | (byte(1) << 8) | byte(2);
        for at in 0..4 {
            if at <= chunk.len() {
                out.push(char::from(ALPHABET[(bits >> (18 - 6 * at)) as usize & 63]));
            } else {
                out.push('=');
            }
        }
    }
    out
}

/// returns the answer a server gives to a client's handshake key.
pub fn accept_key(key: &str) -> String {
    base64(&sha1(format!("{key}{GUID}").as_bytes()))
}

/// returns bytes that differ every call, for handshake keys and masks. a mask only keeps proxies
/// in between from reading frames as something else, so it needs no stronger randomness.
fn noise(state: &mut u64) -> u64 {
    *state ^= *state << 13;
    *state ^= *state >> 7;
    *state ^= *state << 17;
    *state
}

fn seed() -> u64 {
    let since = SystemTime::now().duration_since(UNIX_EPOCH);
    (since.map_or(1, |since| since.as_nanos()) as u64) | 1
}

/// returns a fresh handshake key for a client.
pub fn client_key() -> String {
    let mut state = seed();
    let bytes: Vec<u8> = (0..KEY_BYTES).map(|_| noise(&mut state) as u8).collect();
    base64(&bytes)
}

/// what a peer sent: a whole text message, a ping to answer, or the end.
pub enum Incoming {
    Text(String),
    Ping(Vec<u8>),
    Close,
}

/// reads whole messages from one side, joining fragments.
pub struct Receiver {
    stream: TcpStream,
    partial: Vec<u8>,
}

impl Receiver {
    pub fn new(stream: TcpStream) -> Self {
        Self {
            stream,
            partial: Vec::new(),
        }
    }

    pub fn next(&mut self) -> io::Result<Incoming> {
        loop {
            let (fin, opcode, payload) = read_frame(&mut self.stream)?;
            match opcode {
                OP_PING => return Ok(Incoming::Ping(payload)),
                OP_PONG => {}
                OP_CLOSE => return Ok(Incoming::Close),
                _ => {
                    self.partial.extend(payload);
                    if fin {
                        let whole = std::mem::take(&mut self.partial);
                        let text = String::from_utf8(whole)
                            .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))?;
                        return Ok(Incoming::Text(text));
                    }
                }
            }
        }
    }
}

fn read_frame(stream: &mut TcpStream) -> io::Result<(bool, u8, Vec<u8>)> {
    let mut head = [0u8; 2];
    stream.read_exact(&mut head)?;
    let length = match head[1] & LENGTH {
        LEN_16 => {
            let mut size = [0u8; 2];
            stream.read_exact(&mut size)?;
            u64::from(u16::from_be_bytes(size))
        }
        LEN_64 => {
            let mut size = [0u8; 8];
            stream.read_exact(&mut size)?;
            u64::from_be_bytes(size)
        }
        short => u64::from(short),
    };
    if length > MAX_MESSAGE {
        let kind = io::ErrorKind::InvalidData;
        return Err(io::Error::new(kind, "frame too large"));
    }
    let mut mask = [0u8; 4];
    if head[1] & MASKED != 0 {
        stream.read_exact(&mut mask)?;
    }
    let mut payload = vec![0u8; length as usize];
    stream.read_exact(&mut payload)?;
    for (at, byte) in payload.iter_mut().enumerate() {
        *byte ^= mask[at % 4];
    }
    Ok((head[0] & FIN != 0, head[0] & OPCODE, payload))
}

/// writes frames to one side. a client masks what it sends, as the protocol requires.
pub struct Sender {
    stream: TcpStream,
    masking: Option<u64>,
}

impl Sender {
    pub fn server(stream: TcpStream) -> Self {
        Self {
            stream,
            masking: None,
        }
    }

    pub fn client(stream: TcpStream) -> Self {
        Self {
            stream,
            masking: Some(seed()),
        }
    }

    pub fn text(&mut self, text: &str) -> io::Result<()> {
        self.frame(OP_TEXT, text.as_bytes())
    }

    pub fn pong(&mut self, payload: &[u8]) -> io::Result<()> {
        self.frame(OP_PONG, payload)
    }

    pub fn close(&mut self) -> io::Result<()> {
        self.frame(OP_CLOSE, &[])
    }

    fn frame(&mut self, opcode: u8, payload: &[u8]) -> io::Result<()> {
        let mut frame = vec![FIN | opcode];
        let flag = if self.masking.is_some() { MASKED } else { 0 };
        match payload.len() {
            short if short < usize::from(LEN_16) => frame.push(flag | short as u8),
            medium if medium <= usize::from(u16::MAX) => {
                frame.push(flag | LEN_16);
                frame.extend((medium as u16).to_be_bytes());
            }
            long => {
                frame.push(flag | LEN_64);
                frame.extend((long as u64).to_be_bytes());
            }
        }
        match self.masking.as_mut() {
            Some(state) => {
                let mask = (noise(state) as u32).to_be_bytes();
                frame.extend(mask);
                let masked = |(at, byte): (usize, &u8)| byte ^ mask[at % 4];
                frame.extend(payload.iter().enumerate().map(masked));
            }
            None => frame.extend(payload),
        }
        self.stream.write_all(&frame)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_handshake_answers_the_rfc_example() {
        let accepted = accept_key("dGhlIHNhbXBsZSBub25jZQ==");
        assert_eq!(accepted, "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=");
    }
}
