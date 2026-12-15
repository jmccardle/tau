//! τ core: pure Rust, sans-IO. `tree` is the session tree, `step` one
//! cursor's step, `machine` the session's cursors and frontend calls.
//! `search` finds nodes by their words.

pub mod calibration;
pub mod machine;
pub mod search;
pub mod step;
pub mod transitions;
pub mod tree;
