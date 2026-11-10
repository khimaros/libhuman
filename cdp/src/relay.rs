//! one client connection: everything passes between the client and the browser untouched, except
//! input, which goes to the one hand with the page session it is for. the proxy's own commands use
//! ids far above any a client picks, and their answers come back to the proxy alone. the browser
//! is reached by a websocket of the connection's own, or over a pipe every connection shares.

use crate::hand::Hand;
use crate::http::{self, Request};
use crate::output::Page;
use crate::pipe::Pipe;
use crate::ws::{Incoming, Receiver, Sender};
use serde_json::{Value, json};
use std::collections::HashMap;
use std::io;
use std::net::{Shutdown, TcpStream};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::Duration;

// the browser takes ids of 32 bits, and a client counts up from 1, never reaching this
const PROXY_IDS: u64 = 1 << 30;
const ASK_TIMEOUT: Duration = Duration::from_secs(10);
const HANDLED: [&str; 3] = [
    "Input.dispatchMouseEvent",
    "Input.dispatchKeyEvent",
    "Input.insertText",
];
const INPUT_MARK: &str = "\"Input.";
// the json-rpc code the browser itself answers a failed command with
const SERVER_ERROR: i64 = -32000;
const ID_PREFIX: &str = "{\"id\":";
const ATTACHED: &str = "\"Target.attachedToTarget\"";
const PAGE_PATH: &str = "/devtools/page/";
const BROWSER_PATH: &str = "/devtools/browser/pipe";
const OK: &str = "200 OK";
const NOT_FOUND: &str = "404 Not Found";
const BAD_GATEWAY: &str = "502 Bad Gateway";
const NO_PAGE_SOCKETS: &str = "over a pipe, connect to the browser and attach to its pages";

/// the browser's end of one client connection.
trait Link: Send + Sync {
    fn text(&self, text: &str);
    fn close(&self);
}

/// a websocket to the browser of the connection's own.
struct Socket {
    sender: Mutex<Sender>,
    stream: TcpStream,
}

impl Link for Socket {
    fn text(&self, text: &str) {
        if let Ok(mut sender) = self.sender.lock() {
            let _ = sender.text(text);
        }
    }

    fn close(&self) {
        if let Ok(mut sender) = self.sender.lock() {
            let _ = sender.close();
        }
        let _ = self.stream.shutdown(Shutdown::Both);
    }
}

/// the connection's place on a pipe every connection shares, which stays open when it leaves.
struct Seat {
    pipe: Arc<Pipe>,
    client: u64,
}

impl Link for Seat {
    fn text(&self, text: &str) {
        self.pipe.send(self.client, text);
    }

    fn close(&self) {
        self.pipe.leave(self.client);
    }
}

/// what both directions share: the client's writer and the browser's end, the proxy's commands
/// awaiting answers, and the target each session is attached to, the connection's own page under
/// no session.
pub struct Shared {
    client: Mutex<Sender>,
    browser: Arc<dyn Link>,
    waiting: Mutex<HashMap<u64, mpsc::Sender<String>>>,
    targets: Mutex<HashMap<String, String>>,
    next: AtomicU64,
    socket: TcpStream,
}

impl Shared {
    /// returns the target a session is attached to, if the browser said so.
    pub fn target(&self, session: Option<&str>) -> Option<String> {
        let targets = self.targets.lock().ok()?;
        targets.get(session.unwrap_or_default()).cloned()
    }

    /// notes the target of a session the browser attached, from its event.
    fn attached(&self, text: &str) {
        if let (Some((session, target)), Ok(mut targets)) = (attachment(text), self.targets.lock())
        {
            targets.insert(session, target);
        }
    }

    fn to_client(&self, text: &str) {
        if let Ok(mut client) = self.client.lock() {
            let _ = client.text(text);
        }
    }

    fn to_browser(&self, text: &str) {
        self.browser.text(text);
    }

    fn command(&self, session: Option<&str>, method: &str, params: Value) -> (u64, String) {
        let id = PROXY_IDS + self.next.fetch_add(1, Ordering::Relaxed);
        let mut message = json!({"id": id, "method": method, "params": params});
        if let Some(session) = session {
            message["sessionId"] = json!(session);
        }
        (id, message.to_string())
    }

    /// sends a command of the proxy's own without waiting, as for input the page is sent.
    pub fn tell(&self, session: Option<&str>, method: &str, params: Value) {
        let (_, text) = self.command(session, method, params);
        self.to_browser(&text);
    }

    /// sends a command of the proxy's own and returns its result.
    pub fn ask(&self, session: Option<&str>, method: &str, params: Value) -> Result<Value, String> {
        let (id, text) = self.command(session, method, params);
        let (sender, receiver) = mpsc::channel();
        let waiting = || self.waiting.lock().map_err(|_| "poisoned".to_string());
        waiting()?.insert(id, sender);
        self.to_browser(&text);
        let answer = receiver.recv_timeout(ASK_TIMEOUT);
        waiting()?.remove(&id);
        let answer = answer.map_err(|_| format!("{method} got no answer"))?;
        let answer: Value = serde_json::from_str(&answer).map_err(|error| error.to_string())?;
        match answer.get("error") {
            Some(error) => Err(error["message"].as_str().unwrap_or("error").to_string()),
            None => Ok(answer["result"].clone()),
        }
    }

    /// answers a client's command, in its session.
    pub fn reply(&self, request: &Value, result: Result<Value, String>) {
        let mut answer = match result {
            Ok(result) => json!({"id": request["id"], "result": result}),
            Err(message) => {
                let error = json!({"code": SERVER_ERROR, "message": message});
                json!({"id": request["id"], "error": error})
            }
        };
        if let Some(session) = request.get("sessionId") {
            answer["sessionId"] = session.clone();
        }
        self.to_client(&answer.to_string());
    }

    fn answered(&self, id: u64, text: String) {
        let waiter = self.waiting.lock().ok().and_then(|mut all| all.remove(&id));
        if let Some(waiter) = waiter {
            let _ = waiter.send(text);
        }
    }

    fn close(&self) {
        let _ = self.socket.shutdown(Shutdown::Both);
        self.browser.close();
    }

    /// passes a browser message on: an answer to one of the proxy's commands to it, anything else
    /// to the client.
    fn deliver(&self, text: String) {
        match leading_id(&text) {
            Some(id) if id >= PROXY_IDS => self.answered(id, text),
            _ => {
                if text.contains(ATTACHED) {
                    self.attached(&text);
                }
                self.to_client(&text);
            }
        }
    }
}

/// returns the session and target an attach event names.
fn attachment(text: &str) -> Option<(String, String)> {
    let event: Value = serde_json::from_str(text).ok()?;
    let params = &event["params"];
    let session = params["sessionId"].as_str()?;
    let target = params["targetInfo"]["targetId"].as_str()?;
    Some((session.to_string(), target.to_string()))
}

/// returns the id a browser answer starts with, read without parsing a message that may be large.
pub(crate) fn leading_id(text: &str) -> Option<u64> {
    let rest = text.strip_prefix(ID_PREFIX)?;
    let end = rest.find(|letter: char| !letter.is_ascii_digit());
    rest[..end.unwrap_or(rest.len())].parse().ok()
}

/// returns a client message that is input for a hand, or nothing for one to pass on.
fn handled(text: &str) -> Option<Value> {
    if !text.contains(INPUT_MARK) {
        return None;
    }
    let message: Value = serde_json::from_str(text).ok()?;
    let method = message["method"].as_str()?;
    HANDLED.contains(&method).then_some(message)
}

/// serves one connection: a `/json` listing, or a websocket relayed to the browser at `upstream`,
/// with its input played by `hand`. `own` is the address clients reach the proxy at.
pub fn serve(mut client: TcpStream, upstream: &str, own: &str, hand: &Hand) -> io::Result<()> {
    let request = Request::read(&mut client)?;
    if !request.upgrades() {
        return http::relay_json(&mut client, &request, upstream, own);
    }
    let browser = http::connect(upstream, &request.path)?;
    let socket = Arc::new(Socket {
        sender: Mutex::new(Sender::client(browser.try_clone()?)),
        stream: browser.try_clone()?,
    });
    let link: Arc<dyn Link> = Arc::clone(&socket) as Arc<dyn Link>;
    relay(client, &request, link, hand, move |shared| {
        let mut receiver = Receiver::new(browser);
        while let Ok(incoming) = receiver.next() {
            match incoming {
                Incoming::Text(text) => shared.deliver(text),
                Incoming::Ping(payload) => {
                    if let Ok(mut sender) = socket.sender.lock() {
                        let _ = sender.pong(&payload);
                    }
                }
                Incoming::Close => break,
            }
        }
    })
}

/// serves one connection to a browser reached over `pipe`: the `/json` listings, answered by the
/// proxy since a pipe has none, or a websocket on the browser's own connection. a page's own
/// websocket needs a port, so a client connects to the browser and attaches to its pages.
pub fn serve_pipe(
    mut client: TcpStream,
    pipe: &Arc<Pipe>,
    own: &str,
    hand: &Hand,
) -> io::Result<()> {
    let request = Request::read(&mut client)?;
    if !request.upgrades() {
        return pipe_json(&mut client, &request, pipe, own);
    }
    if request.path.starts_with(PAGE_PATH) {
        return http::respond(
            &mut client,
            NOT_FOUND,
            &json!({"error": NO_PAGE_SOCKETS}).to_string(),
        );
    }
    let (seat, incoming) = pipe.join();
    let link: Arc<dyn Link> = Arc::new(Seat {
        pipe: Arc::clone(pipe),
        client: seat,
    });
    relay(client, &request, link, hand, move |shared| {
        for text in incoming {
            shared.deliver(text);
        }
    })
}

/// answers the listings a client finds the browser by, with websockets that name the proxy.
fn pipe_json(client: &mut TcpStream, request: &Request, pipe: &Pipe, own: &str) -> io::Result<()> {
    let host = request.header("host").unwrap_or(own).to_string();
    let path = request.path.trim_end_matches('/');
    let body = match path {
        "/json/version" => pipe.ask("Browser.getVersion", json!({})).map(|version| {
            json!({"Browser": version["product"], "Protocol-Version": version["protocolVersion"],
                "User-Agent": version["userAgent"], "V8-Version": version["jsVersion"],
                "WebKit-Version": version["revision"],
                "webSocketDebuggerUrl": format!("ws://{host}{BROWSER_PATH}")})
        }),
        "/json" | "/json/list" => pipe.ask("Target.getTargets", json!({})).map(|found| {
            let listed = found["targetInfos"].as_array().cloned().unwrap_or_default();
            let entry = |info: &Value| {
                let id = info["targetId"].as_str().unwrap_or_default();
                json!({"id": id, "type": info["type"], "title": info["title"], "url": info["url"],
                    "webSocketDebuggerUrl": format!("ws://{host}{PAGE_PATH}{id}")})
            };
            Value::Array(listed.iter().map(entry).collect())
        }),
        _ => return http::respond(client, NOT_FOUND, "{}"),
    };
    match body {
        Ok(body) => http::respond(client, OK, &body.to_string()),
        Err(error) => http::respond(client, BAD_GATEWAY, &json!({"error": error}).to_string()),
    }
}

/// relays an upgraded client connection to the browser's end, which `read` passes messages from
/// until the browser goes.
fn relay(
    mut client: TcpStream,
    request: &Request,
    browser: Arc<dyn Link>,
    hand: &Hand,
    read: impl FnOnce(&Shared) + Send + 'static,
) -> io::Result<()> {
    http::accept(&mut client, request)?;
    client.set_nodelay(true)?;
    let shared = Arc::new(Shared {
        client: Mutex::new(Sender::server(client.try_clone()?)),
        browser,
        waiting: Mutex::new(HashMap::new()),
        targets: Mutex::new(HashMap::new()),
        next: AtomicU64::new(0),
        socket: client.try_clone()?,
    });
    if let Some(target) = request.path.strip_prefix(PAGE_PATH)
        && let Ok(mut targets) = shared.targets.lock()
    {
        targets.insert(String::new(), target.to_string());
    }
    let reader = {
        let shared = Arc::clone(&shared);
        thread::spawn(move || {
            read(&shared);
            if let Ok(mut client) = shared.client.lock() {
                let _ = client.close();
            }
            shared.close();
        })
    };
    let result = from_client(client, &shared, hand);
    shared.close();
    let _ = reader.join();
    result
}

fn from_client(stream: TcpStream, shared: &Arc<Shared>, hand: &Hand) -> io::Result<()> {
    let mut receiver = Receiver::new(stream);
    loop {
        match receiver.next()? {
            Incoming::Text(text) => match handled(&text) {
                Some(message) => {
                    let session = message["sessionId"].as_str().map(str::to_string);
                    hand.send(Page::new(Arc::clone(shared), session), message);
                }
                None => shared.to_browser(&text),
            },
            Incoming::Ping(payload) => {
                if let Ok(mut client) = shared.client.lock() {
                    client.pong(&payload)?;
                }
            }
            Incoming::Close => {
                shared.browser.close();
                return Ok(());
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_attach_event_names_the_target_of_its_session() {
        let event = json!({"method": "Target.attachedToTarget", "params": {"sessionId": "S1",
            "targetInfo": {"targetId": "T1", "type": "page"}, "waitingForDebugger": false}});
        let found = attachment(&event.to_string());
        assert_eq!(found, Some(("S1".to_string(), "T1".to_string())));
    }
}
