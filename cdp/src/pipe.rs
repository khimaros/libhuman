//! a browser reached over its own pipe, as chrome opens one with `--remote-debugging-pipe`, so no
//! port of its own is open. every client shares that one connection: each command's id is made
//! unique on the way in and given back on the way out, and an event goes to the client that owns
//! its session, or to every client when none does. what a client turns on for the whole browser,
//! attaching to its targets or hearing of them, the proxy keeps apart per client, so each sees what
//! a connection of its own would show it.

use crate::relay::leading_id;
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet, VecDeque};
use std::io::{BufRead, BufReader, Read, Write};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

const END: u8 = 0;
const ID_PREFIX: &str = "{\"id\":";
// chrome writes an event's own session last, after its params
const SESSION_KEY: &str = ",\"sessionId\":\"";
const RESULT_SESSION: &str = "\"result\":{\"sessionId\":\"";
const ATTACHED: &str = "\"Target.attachedToTarget\"";
const ASK_TIMEOUT: Duration = Duration::from_secs(10);
const AUTO_ATTACH: &str = "Target.setAutoAttach";
const DISCOVER: &str = "Target.setDiscoverTargets";
const ATTACH: &str = "Target.attachToTarget";
const DETACH: &str = "Target.detachFromTarget";
const ATTACHED_EVENT: &str = "Target.attachedToTarget";
const DETACHED_EVENT: &str = "Target.detachedFromTarget";
const TARGET_NEWS: [&str; 3] = [
    "Target.targetCreated",
    "Target.targetInfoChanged",
    "Target.targetDestroyed",
];
// stands for a client that has left, whose sessions the browser is still detaching; clients count
// up from 1
const GONE: u64 = 0;

/// one pipe to a browser, shared by every client of the proxy.
pub struct Pipe {
    writer: Mutex<Box<dyn Write + Send>>,
    clients: Mutex<HashMap<u64, mpsc::Sender<String>>>,
    calls: Mutex<HashMap<u64, (u64, Reply)>>,
    owners: Mutex<HashMap<String, u64>>,
    attach: Mutex<Attach>,
    next_call: AtomicU64,
    next_client: AtomicU64,
}

/// where an answer goes: to the client that asked, under its own id, nowhere for the proxy's own
/// command, or out to a client as the targets it would have discovered.
enum Reply {
    Client(Value),
    Drop,
    Discovered(u64),
}

/// what the browser's one connection has turned on, and for which clients. the browser announces
/// its targets only to the first to ask, so the first of `auto` owns what it attaches, and the
/// proxy attaches the others itself.
#[derive(Default)]
struct Attach {
    auto: Vec<u64>,
    discover: Vec<u64>,
    // sessions attached to the browser's own connection, with their client and target
    roots: HashMap<String, (u64, String)>,
    automatic: HashSet<String>,
    // attaches asked for and not yet made, per target, with whether they stand for auto-attach
    pending: HashMap<String, VecDeque<(u64, bool)>>,
}

impl Attach {
    fn expected(&mut self, target: &str) -> Option<(u64, bool)> {
        let queue = self.pending.get_mut(target)?;
        let next = queue.pop_front();
        if queue.is_empty() {
            self.pending.remove(target);
        }
        next
    }

    /// returns the targets auto-attach has attached, which a client turning it on later is owed.
    fn mirrored(&self) -> Vec<String> {
        let mut targets: Vec<String> = (self.automatic.iter())
            .filter_map(|session| self.roots.get(session))
            .map(|(_, target)| target.clone())
            .collect();
        targets.sort();
        targets.dedup();
        targets
    }

    /// forgets a client, and returns whether it was the last with auto-attach and with discovery
    /// on, and the sessions it leaves attached.
    fn leave(&mut self, client: u64) -> (bool, bool, Vec<String>) {
        let last = (self.auto == [client], self.discover == [client]);
        self.auto.retain(|user| *user != client);
        self.discover.retain(|user| *user != client);
        for (waiting, _) in self.pending.values_mut().flatten() {
            if *waiting == client {
                *waiting = GONE;
            }
        }
        let mut sessions = Vec::new();
        for (session, (owner, _)) in &mut self.roots {
            if *owner == client {
                *owner = GONE;
                self.automatic.remove(session);
                sessions.push(session.clone());
            }
        }
        (last.0, last.1, sessions)
    }
}

/// returns the session an event was sent in, from the end of its text, which a large event need
/// not be parsed for.
fn outer_session(text: &str) -> Option<&str> {
    let body = text.strip_suffix("\"}")?;
    let session = &body[body.rfind(SESSION_KEY)? + SESSION_KEY.len()..];
    (!session.contains('"')).then_some(session)
}

/// returns the session an answer to an attach names.
fn answered_session(text: &str) -> Option<&str> {
    let rest = &text[text.find(RESULT_SESSION)? + RESULT_SESSION.len()..];
    Some(&rest[..rest.find('"')?])
}

impl Pipe {
    /// starts reading a browser's end of a pipe: commands go to `writer`, and answers and events
    /// come from `reader`, each ended by a null byte.
    pub fn new(
        reader: impl Read + Send + 'static,
        writer: impl Write + Send + 'static,
    ) -> Arc<Self> {
        let pipe = Arc::new(Self {
            writer: Mutex::new(Box::new(writer)),
            clients: Mutex::new(HashMap::new()),
            calls: Mutex::new(HashMap::new()),
            owners: Mutex::new(HashMap::new()),
            attach: Mutex::new(Attach::default()),
            next_call: AtomicU64::new(1),
            next_client: AtomicU64::new(1),
        });
        let reading = Arc::clone(&pipe);
        thread::spawn(move || {
            for message in BufReader::new(reader).split(END).map_while(Result::ok) {
                reading.deliver(String::from_utf8_lossy(&message).into_owned());
            }
            if let Ok(mut clients) = reading.clients.lock() {
                clients.clear();
            }
        });
        pipe
    }

    /// adds a client, and returns its number and where the browser's messages for it arrive.
    pub(crate) fn join(&self) -> (u64, mpsc::Receiver<String>) {
        let (sender, receiver) = mpsc::channel();
        let client = self.next_client.fetch_add(1, Ordering::Relaxed);
        if let Ok(mut clients) = self.clients.lock() {
            clients.insert(client, sender);
        }
        (client, receiver)
    }

    /// drops a client, and undoes what it left on the browser's connection, as closing one of its
    /// own would: its sessions are detached, and what only it had turned on is turned off.
    pub(crate) fn leave(&self, client: u64) {
        if let Ok(mut clients) = self.clients.lock() {
            clients.remove(&client);
        }
        if let Ok(mut owners) = self.owners.lock() {
            owners.retain(|_, owner| *owner != client);
        }
        let Some((auto, discover, sessions)) = self.attach.lock().ok().map(|mut a| a.leave(client))
        else {
            return;
        };
        if auto {
            self.quietly(
                AUTO_ATTACH,
                json!({"autoAttach": false, "waitForDebuggerOnStart": false}),
            );
        }
        if discover {
            self.quietly(DISCOVER, json!({"discover": false}));
        }
        for session in sessions {
            self.quietly(DETACH, json!({"sessionId": session}));
        }
    }

    /// sends a client's command under an id no other client's command has, and makes the client
    /// the owner of the session it names.
    pub(crate) fn send(&self, client: u64, text: &str) {
        let Ok(message) = serde_json::from_str::<Value>(text) else {
            return;
        };
        if let Some(session) = message["sessionId"].as_str() {
            self.own(session, client);
        } else if self.browser_wide(client, &message) {
            return;
        }
        self.call(client, Reply::Client(message["id"].clone()), message);
    }

    fn call(&self, client: u64, reply: Reply, mut message: Value) {
        let call = self.next_call.fetch_add(1, Ordering::Relaxed);
        if let Ok(mut calls) = self.calls.lock() {
            calls.insert(call, (client, reply));
        }
        message["id"] = json!(call);
        if let Ok(mut writer) = self.writer.lock() {
            let mut bytes = message.to_string().into_bytes();
            bytes.push(END);
            let _ = writer.write_all(&bytes).and_then(|()| writer.flush());
        }
    }

    /// sends a command of the proxy's own, whose answer nobody needs.
    fn quietly(&self, method: &str, params: Value) {
        self.call(
            GONE,
            Reply::Drop,
            json!({"method": method, "params": params}),
        );
    }

    /// keeps a command for the whole browser to its client, and returns whether it was answered
    /// here: a client turning on what another already has is attached to, or told of, the targets
    /// the browser told the first, before the browser answers it, and one turning off what others
    /// still use is answered without it.
    fn browser_wide(&self, client: u64, message: &Value) -> bool {
        let params = &message["params"];
        let (on, auto) = match message["method"].as_str() {
            Some(AUTO_ATTACH) => (params["autoAttach"].as_bool(), true),
            Some(DISCOVER) => (params["discover"].as_bool(), false),
            Some(ATTACH) => {
                if let Some(target) = params["targetId"].as_str() {
                    self.expect(target, client, false);
                }
                return false;
            }
            _ => return false,
        };
        let Ok(mut attach) = self.attach.lock() else {
            return false;
        };
        let users = if auto {
            &mut attach.auto
        } else {
            &mut attach.discover
        };
        let others = users.iter().any(|user| *user != client);
        users.retain(|user| *user != client);
        if on != Some(true) {
            drop(attach);
            if others {
                self.to_client(
                    client,
                    json!({"id": message["id"], "result": {}}).to_string(),
                );
            }
            return others;
        }
        users.push(client);
        let targets = attach.mirrored();
        drop(attach);
        if others && auto {
            targets
                .iter()
                .for_each(|target| self.mirror(target, client));
        } else if others {
            let listing = json!({"method": "Target.getTargets", "params": {}});
            self.call(client, Reply::Discovered(client), listing);
        }
        false
    }

    fn expect(&self, target: &str, client: u64, auto: bool) {
        if let Ok(mut attach) = self.attach.lock() {
            let queue = attach.pending.entry(target.to_string()).or_default();
            queue.push_back((client, auto));
        }
    }

    /// attaches a client to a target auto-attach attached another to.
    fn mirror(&self, target: &str, client: u64) {
        self.expect(target, client, true);
        self.quietly(ATTACH, json!({"targetId": target, "flatten": true}));
    }

    fn own(&self, session: &str, client: u64) {
        if let Ok(mut owners) = self.owners.lock() {
            owners.insert(session.to_string(), client);
        }
    }

    fn owner(&self, session: &str) -> Option<u64> {
        self.owners.lock().ok()?.get(session).copied()
    }

    fn to_client(&self, client: u64, text: String) {
        if let Some(sender) = self
            .clients
            .lock()
            .ok()
            .and_then(|all| all.get(&client).cloned())
        {
            let _ = sender.send(text);
        }
    }

    fn broadcast(&self, text: &str) {
        let everyone: Vec<_> = (self.clients.lock())
            .map(|all| all.values().cloned().collect())
            .unwrap_or_default();
        for sender in everyone {
            let _ = sender.send(text.to_string());
        }
    }

    /// passes a browser message on: an answer to the client that asked, with its own id back, and
    /// an event to the owner of its session, or as an event of the browser's own connection.
    fn deliver(&self, text: String) {
        if let Some(call) = leading_id(&text) {
            let Some((client, reply)) =
                self.calls.lock().ok().and_then(|mut all| all.remove(&call))
            else {
                return;
            };
            match reply {
                Reply::Client(id) => {
                    if let Some(session) = answered_session(&text) {
                        self.own(session, client);
                    }
                    let rest = &text[ID_PREFIX.len() + call.to_string().len()..];
                    self.to_client(client, format!("{ID_PREFIX}{id}{rest}"));
                }
                Reply::Drop => {}
                Reply::Discovered(client) => self.discovered(client, &text),
            }
            return;
        }
        match outer_session(&text) {
            Some(session) => match self.owner(session) {
                Some(client) => {
                    if text.contains(ATTACHED)
                        && let Ok(event) = serde_json::from_str::<Value>(&text)
                        && let Some(inner) = event["params"]["sessionId"].as_str()
                    {
                        self.own(inner, client);
                    }
                    self.to_client(client, text);
                }
                None => self.broadcast(&text),
            },
            None => self.browser_event(&text),
        }
    }

    /// tells a client of the targets a listing found, as turning discovery on would have.
    fn discovered(&self, client: u64, text: &str) {
        let Ok(answer) = serde_json::from_str::<Value>(text) else {
            return;
        };
        for info in answer["result"]["targetInfos"]
            .as_array()
            .into_iter()
            .flatten()
        {
            let created = json!({"method": "Target.targetCreated", "params": {"targetInfo": info}});
            self.to_client(client, created.to_string());
        }
    }

    /// passes on an event of the browser's own connection: an attach to the client it was made
    /// for, a detach or a message to the client whose session it names, and news of targets to the
    /// clients discovering them.
    fn browser_event(&self, text: &str) {
        let Ok(event) = serde_json::from_str::<Value>(text) else {
            return self.broadcast(text);
        };
        let params = &event["params"];
        let to = match event["method"].as_str().unwrap_or_default() {
            ATTACHED_EVENT => self.attached(params),
            DETACHED_EVENT => self.detached(params),
            news if TARGET_NEWS.contains(&news) => (self.attach.lock().ok())
                .map(|attach| attach.discover.clone())
                .filter(|discovering| !discovering.is_empty()),
            _ => (params["sessionId"].as_str())
                .and_then(|session| self.owner(session))
                .map(|client| vec![client]),
        };
        match to {
            Some(clients) => clients
                .into_iter()
                .for_each(|client| self.to_client(client, text.to_string())),
            None => self.broadcast(text),
        }
    }

    /// returns who a new session on the browser's own connection is for: the client an attach was
    /// asked for, else the first with auto-attach on, whom the others with it on are attached
    /// alongside. a session for a client that has left is detached again.
    fn attached(&self, params: &Value) -> Option<Vec<u64>> {
        let session = params["sessionId"].as_str()?;
        let target = params["targetInfo"]["targetId"].as_str()?;
        let mut attach = self.attach.lock().ok()?;
        let (client, auto, others) = match attach.expected(target) {
            Some((client, auto)) => (client, auto, Vec::new()),
            None => {
                let (first, others) = attach.auto.split_first()?;
                (*first, true, others.to_vec())
            }
        };
        attach.roots.insert(session.into(), (client, target.into()));
        if auto && client != GONE {
            attach.automatic.insert(session.into());
        }
        drop(attach);
        if client == GONE {
            self.quietly(DETACH, json!({"sessionId": session}));
            return Some(Vec::new());
        }
        self.own(session, client);
        others.iter().for_each(|other| self.mirror(target, *other));
        Some(vec![client])
    }

    /// returns who an ended session on the browser's own connection was for, nobody once its
    /// client has left.
    fn detached(&self, params: &Value) -> Option<Vec<u64>> {
        let session = params["sessionId"].as_str()?;
        let root = self.attach.lock().ok().and_then(|mut attach| {
            attach.automatic.remove(session);
            attach.roots.remove(session)
        });
        let owner = self
            .owners
            .lock()
            .ok()
            .and_then(|mut all| all.remove(session));
        match root {
            Some((GONE, _)) => Some(Vec::new()),
            Some((client, _)) => Some(vec![client]),
            None => owner.map(|client| vec![client]),
        }
    }

    /// sends the browser a command of the proxy's own, outside any session, and returns its result.
    pub(crate) fn ask(&self, method: &str, params: Value) -> Result<Value, String> {
        let (client, receiver) = self.join();
        let command = json!({"id": 1, "method": method, "params": params});
        self.send(client, &command.to_string());
        let deadline = Instant::now() + ASK_TIMEOUT;
        let answer = loop {
            let left = deadline.saturating_duration_since(Instant::now());
            match receiver.recv_timeout(left) {
                Ok(text) if leading_id(&text) == Some(1) => break Ok(text),
                Ok(_) => {}
                Err(_) => break Err(format!("{method} got no answer")),
            }
        };
        self.leave(client);
        let answer: Value = serde_json::from_str(&answer?).map_err(|error| error.to_string())?;
        match answer.get("error") {
            Some(error) => Err(error["message"].as_str().unwrap_or("error").to_string()),
            None => Ok(answer["result"].clone()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_events_own_session_is_read_from_its_end() {
        let event =
            r#"{"method":"Page.loadEventFired","params":{"timestamp":1},"sessionId":"AB12"}"#;
        assert_eq!(outer_session(event), Some("AB12"));
        let browser = r#"{"method":"Target.attachedToTarget","params":{"sessionId":"AB12","waitingForDebugger":false}}"#;
        assert_eq!(outer_session(browser), None);
    }
}
