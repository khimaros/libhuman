//! exposes the core to the end-to-end tests, which run in another language.
//!
//! `probe network <model.json> <name> <inputs.json>` prints each step's hidden state and mixture.
//! `probe reach <model.json> <seed> <x0> <y0> <x1> <y1> <width> <height>` prints a reach, with each
//! value as the hex of its bits, so two languages can be compared exactly.

use human::Model;
use serde_json::{Value, json};
use std::path::Path;

fn network(args: &[String]) -> Result<(), String> {
    let model = Model::load(Path::new(&args[0]), 1)?;
    let net = model.network(&args[1]).ok_or("no such network")?;
    let text = std::fs::read_to_string(&args[2]).map_err(|error| error.to_string())?;
    let sequence: Vec<Vec<f64>> = serde_json::from_str::<Value>(&text)
        .map_err(|error| error.to_string())?
        .as_array()
        .ok_or("inputs must be a list")?
        .iter()
        .map(|row| {
            let row = row.as_array().expect("a row of numbers");
            row.iter().map(|v| v.as_f64().expect("a number")).collect()
        })
        .collect();
    let mut hidden: Option<Vec<f64>> = None;
    let mut steps = Vec::new();
    for inputs in &sequence {
        let state = net.step(inputs, hidden.as_deref());
        let mixture: Vec<Value> = net
            .mixture(&state)
            .iter()
            .map(|c| json!([c.weight, c.means, c.sigmas]))
            .collect();
        steps.push(json!({"hidden": state, "mixture": mixture, "stop": net.stop_chance(&state)}));
        hidden = Some(state);
    }
    println!("{}", Value::Array(steps));
    Ok(())
}

fn reach(args: &[String]) -> Result<(), String> {
    let seed: u64 = args[1].parse().map_err(|_| "bad seed")?;
    let numbers: Vec<f64> = args[2..8]
        .iter()
        .map(|value| value.parse().map_err(|_| format!("bad number {value}")))
        .collect::<Result<_, String>>()?;
    let mut model = Model::load(Path::new(&args[0]), seed)?;
    let from = (numbers[0], numbers[1]);
    let points = model.reach(from, (numbers[2], numbers[3]), (numbers[4], numbers[5]));
    for point in points {
        for value in [point.wait_ms, point.x, point.y] {
            println!("{:016x}", value.to_bits());
        }
    }
    Ok(())
}

fn main() -> Result<(), String> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("network") => network(&args[1..]),
        Some("reach") => reach(&args[1..]),
        _ => Err("usage: probe network|reach ...".to_string()),
    }
}
