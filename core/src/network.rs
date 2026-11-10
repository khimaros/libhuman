//! one exported gru and mixture head, stepped one input at a time. every behavior uses this, so
//! the core needs a single runtime.

use crate::rng::Rng;
use serde_json::Value;

const MIXTURES: usize = 5;
const MIN_SIGMA: f64 = 1e-3;
const SIGMOID_LIMIT: f64 = 30.0;
const SOFTPLUS_LIMIT: f64 = 30.0;
const GATES: usize = 3;

type Matrix = Vec<Vec<f64>>;

pub struct Component {
    pub weight: f64,
    pub means: Vec<f64>,
    pub sigmas: Vec<f64>,
}

pub struct Network {
    ih: Matrix,
    hh: Matrix,
    bi: Vec<f64>,
    bh: Vec<f64>,
    head: Matrix,
    head_bias: Vec<f64>,
    stop_weight: Option<Matrix>,
    stop_bias: Option<Vec<f64>>,
    pub embedding: Option<Matrix>,
    size: usize,
    outputs: usize,
}

fn vector(value: &Value, name: &str) -> Result<Vec<f64>, String> {
    let items = value[name].as_array().ok_or(format!("{name} is missing"))?;
    items
        .iter()
        .map(|item| item.as_f64().ok_or(format!("{name} holds a non number")))
        .collect()
}

fn matrix(value: &Value, name: &str) -> Result<Matrix, String> {
    let rows = value[name].as_array().ok_or(format!("{name} is missing"))?;
    rows.iter()
        .map(|row| {
            let items = row.as_array().ok_or(format!("{name} has a bad row"))?;
            items
                .iter()
                .map(|item| item.as_f64().ok_or(format!("{name} holds a non number")))
                .collect()
        })
        .collect()
}

fn dot(row: &[f64], values: &[f64]) -> f64 {
    row.iter().zip(values).map(|(a, b)| a * b).sum()
}

fn sigmoid(value: f64) -> f64 {
    1.0 / (1.0 + (-value.clamp(-SIGMOID_LIMIT, SIGMOID_LIMIT)).exp())
}

fn softplus(value: f64) -> f64 {
    if value < SOFTPLUS_LIMIT {
        value.exp().ln_1p()
    } else {
        value
    }
}

impl Network {
    pub fn from_json(weights: &Value) -> Result<Self, String> {
        let hh = matrix(weights, "gru.weight_hh_l0")?;
        let head = matrix(weights, "head.weight")?;
        let has = |name: &str| !weights[name].is_null();
        Ok(Self {
            ih: matrix(weights, "gru.weight_ih_l0")?,
            bi: vector(weights, "gru.bias_ih_l0")?,
            bh: vector(weights, "gru.bias_hh_l0")?,
            head_bias: vector(weights, "head.bias")?,
            stop_weight: has("stop.weight")
                .then(|| matrix(weights, "stop.weight"))
                .transpose()?,
            stop_bias: has("stop.bias")
                .then(|| vector(weights, "stop.bias"))
                .transpose()?,
            embedding: has("embedding.weight")
                .then(|| matrix(weights, "embedding.weight"))
                .transpose()?,
            size: hh.len() / GATES,
            outputs: (head.len() / MIXTURES - 1) / 2,
            hh,
            head,
        })
    }

    pub fn hidden_size(&self) -> usize {
        self.size
    }

    /// returns one gate's input and hidden parts, which the new state keeps apart.
    fn gate(&self, index: usize, inputs: &[f64], hidden: &[f64]) -> (Vec<f64>, Vec<f64>) {
        let rows = (index * self.size)..((index + 1) * self.size);
        let from_input = rows.clone().map(|r| dot(&self.ih[r], inputs) + self.bi[r]);
        let from_hidden = rows.map(|r| dot(&self.hh[r], hidden) + self.bh[r]);
        (from_input.collect(), from_hidden.collect())
    }

    /// advances the gru once, in the same order as torch: reset, update, then the new state.
    pub fn step(&self, inputs: &[f64], hidden: Option<&[f64]>) -> Vec<f64> {
        let zeros = vec![0.0; self.size];
        let hidden = hidden.unwrap_or(&zeros);
        let sum = |(a, b): (Vec<f64>, Vec<f64>)| -> Vec<f64> {
            a.iter().zip(&b).map(|(x, y)| sigmoid(x + y)).collect()
        };
        let reset = sum(self.gate(0, inputs, hidden));
        let update = sum(self.gate(1, inputs, hidden));
        let (new_input, new_hidden) = self.gate(2, inputs, hidden);
        (0..self.size)
            .map(|i| {
                let fresh = (new_input[i] + reset[i] * new_hidden[i]).tanh();
                (1.0 - update[i]) * fresh + update[i] * hidden[i]
            })
            .collect()
    }

    /// returns each component, with weights left as plain logits.
    pub fn mixture(&self, hidden: &[f64]) -> Vec<Component> {
        let width = 1 + 2 * self.outputs;
        let parts: Vec<f64> = self
            .head
            .iter()
            .zip(&self.head_bias)
            .map(|(row, bias)| dot(row, hidden) + bias)
            .collect();
        parts
            .chunks(width)
            .map(|chunk| Component {
                weight: chunk[0],
                means: chunk[1..=self.outputs].to_vec(),
                sigmas: chunk[1 + self.outputs..]
                    .iter()
                    .map(|value| softplus(*value) + MIN_SIGMA)
                    .collect(),
            })
            .collect()
    }

    pub fn sample(&self, hidden: &[f64], rng: &mut Rng) -> Vec<f64> {
        let components = self.mixture(hidden);
        let peak = components
            .iter()
            .map(|c| c.weight)
            .fold(f64::NEG_INFINITY, f64::max);
        let chances: Vec<f64> = components.iter().map(|c| (c.weight - peak).exp()).collect();
        let chosen = &components[rng.choose(&chances)];
        chosen
            .means
            .iter()
            .zip(&chosen.sigmas)
            .map(|(mean, sigma)| rng.gauss(*mean, *sigma))
            .collect()
    }

    /// returns the chance that a sequence ends here, for networks that decide that.
    pub fn stop_chance(&self, hidden: &[f64]) -> Option<f64> {
        let (weight, bias) = (self.stop_weight.as_ref()?, self.stop_bias.as_ref()?);
        Some(sigmoid(dot(&weight[0], hidden) + bias[0]))
    }

    pub fn stops(&self, hidden: &[f64], rng: &mut Rng) -> bool {
        rng.uniform() < self.stop_chance(hidden).unwrap_or(1.0)
    }

    /// samples a behavior that has no history, as a sequence of one.
    pub fn once(&self, inputs: &[f64], rng: &mut Rng) -> Vec<f64> {
        self.sample(&self.step(inputs, None), rng)
    }
}
