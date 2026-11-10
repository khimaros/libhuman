//! every primitive behind one json request, so a language binding stays a few lines and adding a
//! primitive does not change the c interface.

use crate::heuristic::Report;
use crate::intent::{Action, Chunk, Fact, Intent, Pace, Target, Then};
use crate::model::{Model, Point};
use serde_json::{Value, json};

fn number(request: &Value, name: &str) -> Result<f64, String> {
    request[name]
        .as_f64()
        .ok_or(format!("{name} must be a number"))
}

fn text<'a>(request: &'a Value, name: &str) -> Result<&'a str, String> {
    request[name].as_str().ok_or(format!("{name} must be text"))
}

type Spot = (f64, f64);

fn from_to(request: &Value) -> Result<(Spot, Spot), String> {
    let at = (number(request, "x0")?, number(request, "y0")?);
    Ok((at, (number(request, "x1")?, number(request, "y1")?)))
}

/// returns a passage on screen as (left, top, width, height).
fn passage(request: &Value) -> Result<[f64; 4], String> {
    Ok([
        number(request, "left")?,
        number(request, "top")?,
        number(request, "width")?,
        number(request, "height")?,
    ])
}

fn points(points: &[Point]) -> Value {
    points
        .iter()
        .map(|point| json!([point.wait_ms, point.x, point.y]))
        .collect()
}

/// returns each report with the pixels the host's curve expects it to move the pointer, so a caller
/// playing them one at a time knows where the pointer should be.
fn reports(model: &Model, reports: &[Report]) -> Value {
    reports
        .iter()
        .zip(model.host.motion(reports))
        .map(|(report, (px, py))| json!([report.wait_ms, report.dx, report.dy, px, py]))
        .collect()
}

/// steps one network through a sequence, so a binding can check it against another runtime.
fn network(model: &Model, request: &Value) -> Result<Value, String> {
    let name = text(request, "name")?;
    let net = model
        .network(name)
        .ok_or(format!("the file has no {name} model"))?;
    let steps = request["inputs"]
        .as_array()
        .ok_or("inputs must be a list")?;
    let (mut hidden, mut rows) = (None::<Vec<f64>>, Vec::with_capacity(steps.len()));
    for step in steps {
        let inputs: Vec<f64> = step
            .as_array()
            .ok_or("each step must be a list")?
            .iter()
            .map(|value| value.as_f64().ok_or("each input must be a number"))
            .collect::<Result<_, _>>()?;
        let state = net.step(&inputs, hidden.as_deref());
        let mixture: Vec<Value> = net
            .mixture(&state)
            .iter()
            .map(|part| json!([part.weight, part.means, part.sigmas]))
            .collect();
        rows.push(json!({"hidden": state, "mixture": mixture, "stop": net.stop_chance(&state)}));
        hidden = Some(state);
    }
    Ok(Value::Array(rows))
}

fn target(request: &Value) -> Result<Target, String> {
    Ok(Target {
        x: number(request, "x")?,
        y: number(request, "y")?,
        width: number(request, "width")?,
        height: number(request, "height")?,
    })
}

/// returns a request's list of key names, empty when it has none.
fn keys(request: &Value) -> Result<Vec<String>, String> {
    let Some(keys) = request.get("keys").filter(|keys| !keys.is_null()) else {
        return Ok(Vec::new());
    };
    keys.as_array()
        .ok_or("keys must be a list")?
        .iter()
        .map(|key| {
            key.as_str()
                .map(str::to_string)
                .ok_or("each key must be text".to_string())
        })
        .collect()
}

/// returns the intent a request starts, or nothing for any other request.
fn intent(method: &str, request: &Value) -> Result<Option<Intent>, String> {
    let or = |name: &str, default: f64| request[name].as_f64().unwrap_or(default);
    Ok(Some(match method {
        "move" => Intent::Move {
            target: target(request)?,
            keys: keys(request)?,
        },
        "click" => Intent::Click {
            target: target(request)?,
            button: or("button", 0.0) as usize,
            clicks: or("clicks", 1.0) as u32,
            keys: keys(request)?,
        },
        "drag" => Intent::Drag {
            target: target(request)?,
            to: (number(request, "to_x")?, number(request, "to_y")?),
            drop: (or("drop_width", 0.0), or("drop_height", 0.0)),
            keys: keys(request)?,
        },
        "hold" => Intent::Hold {
            target: target(request)?,
            ms: number(request, "ms")?,
            keys: keys(request)?,
        },
        "wheel" => Intent::Wheel {
            notches: number(request, "notches")? as i32,
            pane: request.get("x").map(|_| target(request)).transpose()?,
        },
        "type" => Intent::Type {
            text: text(request, "text")?.to_string(),
            terminal: request["terminal"].as_bool().unwrap_or(false),
            mistakes: request["mistakes"].as_bool().unwrap_or(true),
        },
        "hold_key" => Intent::HoldKey {
            key: text(request, "key")?.to_string(),
            ms: number(request, "ms")?,
        },
        "chord" => Intent::Chord {
            keys: keys(request)?,
        },
        "rest" => Intent::Rest {
            ms: number(request, "ms")?,
            since_key_ms: request["since_key_ms"].as_f64(),
            since_mouse_ms: request["since_mouse_ms"].as_f64(),
        },
        "find_pointer" => Intent::FindPointer,
        "held" => Intent::Held {
            ms: number(request, "ms")?,
        },
        "read_words" => Intent::ReadWords {
            passage: passage(request)?,
            lines: number(request, "lines")?,
            words: number(request, "words")?,
        },
        _ => return Ok(None),
    }))
}

/// returns what an intent request says about the time before it, all of it optional.
fn pace(request: &Value) -> Pace {
    Pace {
        idle_ms: request["idle_ms"].as_f64(),
        new_step: request["new_step"].as_bool().unwrap_or(false),
        shown: request["shown"].as_f64().unwrap_or(0.0),
    }
}

/// returns a chunk as `events`, each a list led by its wait and kind, and `then`.
fn chunk(chunk: &Chunk) -> Value {
    let events: Vec<Value> = chunk
        .events
        .iter()
        .map(|event| {
            let wait = event.wait_ms;
            match &event.action {
                Action::Move { dx, dy, x, y } => json!([wait, "move", dx, dy, x, y]),
                Action::Down { button, count } => json!([wait, "down", button, count]),
                Action::Up { button, count } => json!([wait, "up", button, count]),
                Action::Wheel { notches } => json!([wait, "wheel", notches]),
                Action::KeyDown(key) => json!([wait, "key_down", key]),
                Action::KeyUp(key) => json!([wait, "key_up", key]),
                Action::Wait => json!([wait, "wait"]),
            }
        })
        .collect();
    let then = match chunk.then {
        Then::Glance => "glance",
        Then::Done => "done",
        Then::Lost => "lost",
    };
    json!({"events": events, "then": then})
}

/// returns the facts a request reports. a target of null says it is gone.
fn facts(request: &Value) -> Result<Vec<Fact>, String> {
    let mut facts = Vec::new();
    if let Some(at) = request.get("pointer") {
        let coordinate = |index: usize| at[index].as_f64().ok_or("pointer must be [x, y]");
        facts.push(Fact::Pointer(coordinate(0)?, coordinate(1)?));
    }
    match request.get("target") {
        Some(Value::Null) => facts.push(Fact::Target(None)),
        Some(box_) => {
            let side = |index: usize| {
                box_[index]
                    .as_f64()
                    .ok_or("target must be [x, y, width, height]")
            };
            let target = Target {
                x: side(0)?,
                y: side(1)?,
                width: side(2)?,
                height: side(3)?,
            };
            facts.push(Fact::Target(Some(target)));
        }
        None => {}
    }
    if let Some(on) = request["on_target"].as_bool() {
        facts.push(Fact::OnTarget(on));
    }
    if let Some(count) = request["taken_over"].as_u64() {
        facts.push(Fact::TakenOver(count as usize));
    }
    Ok(facts)
}

/// paces one keyboard report, given as a list of bytes.
fn key_report(model: &mut Model, request: &Value) -> Result<Value, String> {
    let report: Vec<u8> = request["report"]
        .as_array()
        .ok_or("report must be a list")?
        .iter()
        .map(|byte| {
            byte.as_u64()
                .and_then(|byte| u8::try_from(byte).ok())
                .ok_or("each report byte must be 0 to 255")
        })
        .collect::<Result<_, _>>()?;
    let live = request["live"].as_bool().unwrap_or(false);
    let steps = model.key_report(&report, number(request, "idle_ms")?, live)?;
    Ok(steps
        .iter()
        .map(|(wait_ms, report)| json!([wait_ms, report]))
        .collect())
}

fn mouse(model: &mut Model, method: &str, request: &Value) -> Result<Value, String> {
    let size = || -> Result<(f64, f64), String> {
        Ok((number(request, "width")?, number(request, "height")?))
    };
    Ok(match method {
        "press_offset" => {
            let (width, height) = size()?;
            json!(model.press_offset(width, height)?)
        }
        "click_times" => {
            let (width, height) = size()?;
            json!(model.click_times(width, height, number(request, "button")? as usize)?)
        }
        "double_gap" => json!(model.double_gap(number(request, "width")?)?),
        "double_times" => json!(model.double_times(number(request, "width")?)?),
        "drag_times" => {
            let (width, height) = size()?;
            json!(model.drag_times(number(request, "distance")?, width, height)?)
        }
        "reach" => {
            let (from, to) = from_to(request)?;
            points(&model.reach(from, to, size()?))
        }
        "move_to" => {
            let to = (number(request, "x")?, number(request, "y")?);
            let carrying = request["carrying"].as_bool().unwrap_or(false);
            let plan = model.move_to(to, size()?, carrying);
            reports(model, &plan)
        }
        "correct" => {
            let seen = (number(request, "seen_x")?, number(request, "seen_y")?);
            let to = (number(request, "x")?, number(request, "y")?);
            let fix = model.correct(seen, to, size()?);
            reports(model, &fix)
        }
        "stroke" => {
            let (from, to) = from_to(request)?;
            points(&model.stroke(from, to, number(request, "ms")?))
        }
        "read_path" => {
            let from = (number(request, "x0")?, number(request, "y0")?);
            let path = model.read_path(
                from,
                passage(request)?,
                number(request, "lines")?,
                number(request, "ms")?,
            );
            points(&path)
        }
        "read" => {
            let plan = model.read(
                passage(request)?,
                number(request, "lines")?,
                number(request, "ms")?,
            );
            reports(model, &plan)
        }
        _ => return Err(format!("unknown method {method}")),
    })
}

/// runs one request given as text, and returns json holding `ok` or `error`. every way of reaching
/// the core goes through here.
pub fn reply(model: &mut Model, request: &str) -> String {
    let answer = serde_json::from_str(request)
        .map_err(|error| error.to_string())
        .and_then(|request| call(model, &request));
    match answer {
        Ok(value) => json!({"ok": value}).to_string(),
        Err(error) => json!({"error": error}).to_string(),
    }
}

/// runs one request and returns its result.
pub fn call(model: &mut Model, request: &Value) -> Result<Value, String> {
    let method = text(request, "method")?;
    Ok(match method {
        "hold_time" => {
            let key = request["key"].as_bool().unwrap_or(false);
            json!(model.hold_time(number(request, "wanted")?, key)?)
        }
        "cue_reaction" => json!(model.cue_reaction(request["key"].as_bool().unwrap_or(false))),
        "pause" => json!(model.pause(
            text(request, "before")?,
            text(request, "after")?,
            number(request, "shown")?,
            request["new_step"].as_bool().unwrap_or(false),
        )?),
        "scroll" => json!(model.scroll(number(request, "notches")? as usize)?),
        "typing" => {
            let terminal = request["terminal"].as_bool().unwrap_or(false);
            let events = model.typing(text(request, "text")?, terminal)?;
            events
                .iter()
                .map(|event| {
                    let action = if event.down { "down" } else { "up" };
                    json!([event.at_ms, action, event.key])
                })
                .collect()
        }
        "ping" => Value::Null,
        "configure" => {
            model.configure(&request["settings"]);
            Value::Null
        }
        "see" => {
            model.see(number(request, "x")?, number(request, "y")?);
            Value::Null
        }
        "played" => {
            model.played(number(request, "count")? as usize);
            Value::Null
        }
        "move_direct" => {
            let to = (number(request, "x")?, number(request, "y")?);
            let plan = model.move_direct(
                to,
                number(request, "counts")?,
                number(request, "report_ms")?,
            );
            reports(model, &plan)
        }
        "gain_curve" => json!(model.host.curve()),
        "set_position" => {
            let keep_rest = request["keep_rest"].as_bool().unwrap_or(false);
            model.set_position(number(request, "x")?, number(request, "y")?, keep_rest);
            Value::Null
        }
        "note_desk" => {
            model.note_desk(number(request, "dx")?, number(request, "dy")?);
            Value::Null
        }
        "key_report" => key_report(model, request)?,
        "position" => json!(model.position()),
        "settle" => json!(model.settle()),
        "read_time" => json!(model.read_time(number(request, "words")?)?),
        "click_drift" => json!(model.click_drift()),
        "fidget" => {
            let nudge = model.fidget();
            reports(model, &nudge)
        }
        "scroll_steps" => {
            let steps = model.scroll_steps(number(request, "notches")? as i32)?;
            steps
                .iter()
                .map(|step| json!([step.wait_ms, step.notch, step.dx, step.dy]))
                .collect()
        }
        "set_mistake_rate" => {
            model.mistake_rate = number(request, "rate")?;
            Value::Null
        }
        "network" => network(model, request)?,
        "next" => chunk(&model.next_chunk()?),
        "observe" => {
            for fact in facts(request)? {
                model.observe(fact)?;
            }
            Value::Null
        }
        _ => match intent(method, request)? {
            Some(intent) => chunk(&model.begin(intent, pace(request))?),
            None => mouse(model, method, request)?,
        },
    })
}
