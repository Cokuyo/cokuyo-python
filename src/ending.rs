//! The end of Python.
//!
//! Before 3.14, Python ends any other thread that comes back to it while it ends,
//! and what is of Rust in that thread aborts the whole process. So, from then on,
//! those threads stay where they are.

use std::sync::OnceLock;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread::{self, ThreadId};
use std::time::{Duration, Instant};

use pyo3::prelude::*;

/// The thread that ends Python, which goes on working with it.
static ENDING: OnceLock<ThreadId> = OnceLock::new();

/// How many threads are back in Python, in code of Rust.
static BACK: AtomicUsize = AtomicUsize::new(0);

/// A thread that is back in Python. Python does not end until this is dropped.
pub(crate) struct Back(());

impl Back {
    /// It is asked for before going back. `None` when Python is ending.
    pub(crate) fn new() -> Option<Self> {
        BACK.fetch_add(1, Ordering::SeqCst);
        let back = Self(());
        match ENDING.get() {
            Some(ending) if *ending != thread::current().id() => None,
            _ => Some(back),
        }
    }
}

impl Drop for Back {
    fn drop(&mut self) {
        BACK.fetch_sub(1, Ordering::SeqCst);
    }
}

/// Stays until the process ends.
pub(crate) fn stay() -> ! {
    loop {
        thread::park();
    }
}

/// Does something that does not need Python, and lets its other threads work.
pub(crate) fn detached(py: Python<'_>, action: impl FnOnce() + Send) {
    let _back = py.detach(|| {
        action();
        Back::new().unwrap_or_else(|| stay())
    });
}

/// Python calls it when it is about to end.
#[pyfunction]
pub(crate) fn end(py: Python<'_>) {
    /// In a process that was forked, some may never leave.
    const PATIENCE: Duration = Duration::from_secs(1);
    ENDING.get_or_init(|| thread::current().id());
    py.detach(|| {
        let since = Instant::now();
        while BACK.load(Ordering::SeqCst) > 0 && since.elapsed() < PATIENCE {
            thread::sleep(Duration::from_millis(1));
        }
    });
}
