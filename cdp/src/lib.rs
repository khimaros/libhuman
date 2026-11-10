//! a devtools protocol proxy. a browser automation tool connects to it instead of the browser,
//! and its pointer and key input is played by the human core as a person's hand would make it,
//! while everything else passes through untouched. one hand plays every page, through an output
//! the host chooses: the devtools protocol's own input, X events, or the host's own.

pub mod hand;
mod http;
mod keys;
pub mod output;
pub mod pipe;
mod relay;
mod ws;
pub mod x11;

pub use hand::{Cue, HEURISTIC, Hand, Hold, Patience, Played, Stop, load};
pub use output::{Cdp, Frame, Output, Page};
pub use pipe::Pipe;
pub use relay::{serve, serve_pipe};
pub use x11::X11;
