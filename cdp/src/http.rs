//! the little http a devtools endpoint needs: the `/json` listings, whose websocket urls must name
//! the proxy instead of the browser, and the websocket handshakes on both sides.

use crate::ws;
use std::io::{self, Read, Write};
use std::net::TcpStream;

const HEAD_END: &[u8] = b"\r\n\r\n";
const MAX_HEAD: usize = 64 * 1024;
const BAD_GATEWAY: &str = "502 Bad Gateway";

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message.to_string())
}

/// reads a request or response head a byte at a time, so nothing after it is taken from the
/// stream before the websocket starts.
fn read_head(stream: &mut TcpStream) -> io::Result<String> {
    let mut head = Vec::new();
    let mut byte = [0u8; 1];
    while !head.ends_with(HEAD_END) {
        if head.len() > MAX_HEAD {
            return Err(invalid("head too large"));
        }
        stream.read_exact(&mut byte)?;
        head.push(byte[0]);
    }
    String::from_utf8(head).map_err(|_| invalid("head is not text"))
}

/// a request's path and headers, with header names in lowercase.
pub struct Request {
    pub path: String,
    headers: Vec<(String, String)>,
}

impl Request {
    pub fn read(stream: &mut TcpStream) -> io::Result<Self> {
        let head = read_head(stream)?;
        let mut lines = head.lines();
        let path = lines
            .next()
            .and_then(|line| line.split_whitespace().nth(1))
            .ok_or_else(|| invalid("no request line"))?
            .to_string();
        let headers = lines
            .filter_map(|line| line.split_once(':'))
            .map(|(name, value)| (name.trim().to_lowercase(), value.trim().to_string()))
            .collect();
        Ok(Self { path, headers })
    }

    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(key, _)| key == name)
            .map(|(_, value)| value.as_str())
    }

    pub fn upgrades(&self) -> bool {
        self.header("upgrade")
            .is_some_and(|value| value.eq_ignore_ascii_case("websocket"))
    }
}

fn content_length(head: &str) -> Option<usize> {
    head.lines()
        .filter_map(|line| line.split_once(':'))
        .find(|(name, _)| name.trim().eq_ignore_ascii_case("content-length"))
        .and_then(|(_, value)| value.trim().parse().ok())
}

/// fetches a path from the browser's endpoint and returns its status line and body.
fn fetch(upstream: &str, path: &str) -> io::Result<(String, String)> {
    let mut stream = TcpStream::connect(upstream)?;
    let request = format!("GET {path} HTTP/1.1\r\nHost: {upstream}\r\nConnection: close\r\n\r\n");
    stream.write_all(request.as_bytes())?;
    let head = read_head(&mut stream)?;
    let mut body = Vec::new();
    match content_length(&head) {
        Some(length) => {
            body.resize(length, 0);
            stream.read_exact(&mut body)?;
        }
        None => {
            stream.read_to_end(&mut body)?;
        }
    }
    let line = head.lines().next().unwrap_or_default();
    let status = line.split_once(' ').map_or(BAD_GATEWAY, |(_, rest)| rest);
    let body = String::from_utf8_lossy(&body).into_owned();
    Ok((status.to_string(), body))
}

/// answers a plain request with the browser's answer, its urls pointing at the proxy.
pub fn relay_json(
    client: &mut TcpStream,
    request: &Request,
    upstream: &str,
    own: &str,
) -> io::Result<()> {
    let host = request.header("host").unwrap_or(own);
    let (status, body) = fetch(upstream, &request.path)?;
    respond(client, &status, &body.replace(upstream, host))
}

/// answers a plain request with a json body.
pub fn respond(client: &mut TcpStream, status: &str, body: &str) -> io::Result<()> {
    write!(
        client,
        "HTTP/1.1 {status}\r\nContent-Type: application/json; charset=UTF-8\r\n\
         Content-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    )
}

/// completes a client's websocket handshake.
pub fn accept(client: &mut TcpStream, request: &Request) -> io::Result<()> {
    let key = request
        .header("sec-websocket-key")
        .ok_or_else(|| invalid("no websocket key"))?;
    write!(
        client,
        "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\
         Sec-WebSocket-Accept: {}\r\n\r\n",
        ws::accept_key(key)
    )
}

/// opens a websocket to the browser at the path the client asked the proxy for.
pub fn connect(upstream: &str, path: &str) -> io::Result<TcpStream> {
    let mut stream = TcpStream::connect(upstream)?;
    stream.set_nodelay(true)?;
    write!(
        stream,
        "GET {path} HTTP/1.1\r\nHost: {upstream}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\
         Sec-WebSocket-Key: {}\r\nSec-WebSocket-Version: 13\r\n\r\n",
        ws::client_key()
    )?;
    let head = read_head(&mut stream)?;
    if head.split_whitespace().nth(1) != Some("101") {
        let line = head.lines().next().unwrap_or("the browser refused");
        return Err(invalid(line));
    }
    Ok(stream)
}
