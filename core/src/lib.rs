//! runs exported libhuman models without any machine learning runtime, so every language binding
//! gets the same output for the same seed.

mod accents;
pub mod behaviors;
pub mod call;
pub mod ffi;
pub mod heuristic;
pub mod host;
pub mod intent;
pub mod model;
pub mod network;
pub mod rng;
pub mod stream;

pub use behaviors::KeyEvent;
pub use call::{call, reply};
pub use intent::{Action, Chunk, Event, Fact, Intent, Pace, Target, Then};
pub use model::{Model, Point};
pub use network::Network;
pub use rng::Rng;
