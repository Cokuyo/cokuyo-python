//! Waiting, from Python, for what the SDK does in its own threads.

use std::pin::pin;
use std::sync::{Mutex, PoisonError};
use std::time::Duration;

use pyo3::prelude::*;
use tokio::runtime::{Builder, Runtime};
use tokio::time::timeout;

use crate::errors::{closed, invalid};
use crate::logs;

/// How often Python looks at Ctrl+C while it waits.
const LOOK: Duration = Duration::from_millis(100);

/// Where the clients of this process work.
pub(crate) struct Engine {
    process: u32,
    runtime: Runtime,
}

/// The one of this process. A process that was forked has none of the threads of
/// its parent, so it needs its own.
static ENGINE: Mutex<Option<&'static Engine>> = Mutex::new(None);

impl Engine {
    pub(crate) fn of_this_process() -> PyResult<&'static Self> {
        let mut engine = ENGINE.lock().unwrap_or_else(PoisonError::into_inner);
        match *engine {
            Some(engine) if engine.is_here() => Ok(engine),
            _ => {
                logs::start()?;
                let runtime = Builder::new_multi_thread()
                    .worker_threads(2)
                    .thread_name("cokuyo")
                    .enable_all()
                    .build()?;
                let new = Box::leak(Box::new(Self {
                    process: std::process::id(),
                    runtime,
                }));
                Ok(engine.insert(new))
            }
        }
    }

    pub(crate) fn is_here(&self) -> bool {
        self.process == std::process::id()
    }

    /// Waits for something without keeping the other threads of Python from
    /// working. Ctrl+C ends the wait.
    pub(crate) fn wait<T: Send>(
        &self,
        py: Python<'_>,
        action: impl Future<Output = T> + Send,
    ) -> PyResult<T> {
        if !self.is_here() {
            return Err(closed(
                py,
                "it belongs to the process that this one forked: connect again here",
            ));
        }
        let mut action = pin!(action);
        loop {
            let done = py.detach(|| {
                self.runtime
                    .block_on(async { timeout(LOOK, action.as_mut()).await })
            });
            match done {
                Ok(done) => return Ok(done),
                Err(_) => py.check_signals()?,
            }
        }
    }
}

/// A time in seconds, as Python gives them.
pub(crate) fn seconds(py: Python<'_>, seconds: f64) -> PyResult<Duration> {
    Duration::try_from_secs_f64(seconds)
        .map_err(|_| invalid(py, &format!("{seconds} is not a number of seconds to wait")))
}
