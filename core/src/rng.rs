//! our own generator, because a library's generator can change between releases and that would
//! silently change every output for a seed. this is xoshiro256** seeded through splitmix64.

use std::f64::consts::TAU;

const SPLITMIX_STEP: u64 = 0x9e37_79b9_7f4a_7c15;
const SPLITMIX_MUL_A: u64 = 0xbf58_476d_1ce4_e5b9;
const SPLITMIX_MUL_B: u64 = 0x94d0_49bb_1331_11eb;
const UNIT_FLOAT: f64 = 1.0 / (1u64 << 53) as f64;
const FLOAT_SHIFT: u32 = 11;

pub struct Rng {
    state: [u64; 4],
}

impl Rng {
    pub fn new(seed: u64) -> Self {
        let mut mixer = seed;
        Self {
            state: std::array::from_fn(|_| splitmix(&mut mixer)),
        }
    }

    pub fn next_u64(&mut self) -> u64 {
        let [a, b, c, d] = self.state;
        let out = b.wrapping_mul(5).rotate_left(7).wrapping_mul(9);
        let (c, d) = (c ^ a, d ^ b);
        self.state = [a ^ d, b ^ c, c ^ (b << 17), d.rotate_left(45)];
        out
    }

    /// returns a value in [0, 1).
    pub fn uniform(&mut self) -> f64 {
        (self.next_u64() >> FLOAT_SHIFT) as f64 * UNIT_FLOAT
    }

    /// box-muller, keeping no spare value, so a draw always uses exactly two numbers. this keeps
    /// the stream's position easy to reason about when a port is compared against it.
    pub fn gauss(&mut self, mean: f64, sigma: f64) -> f64 {
        let radius = (-2.0 * (1.0 - self.uniform()).ln()).sqrt();
        mean + sigma * radius * (TAU * self.uniform()).cos()
    }

    /// picks an index in proportion to non-negative chances.
    pub fn choose(&mut self, chances: &[f64]) -> usize {
        let mut left = self.uniform() * chances.iter().sum::<f64>();
        for (index, chance) in chances.iter().enumerate() {
            left -= chance;
            if left < 0.0 {
                return index;
            }
        }
        chances.len() - 1
    }
}

fn splitmix(state: &mut u64) -> u64 {
    *state = state.wrapping_add(SPLITMIX_STEP);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(SPLITMIX_MUL_A);
    z = (z ^ (z >> 27)).wrapping_mul(SPLITMIX_MUL_B);
    z ^ (z >> 31)
}
