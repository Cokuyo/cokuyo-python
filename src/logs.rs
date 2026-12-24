//! What the SDK has to say goes to the logger `cokuyo` of Python.

use std::fmt::{self, Write};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Mutex, PoisonError};

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use tracing::field::{Field, Visit};
use tracing::{Event, Level, Metadata, Subscriber};
use tracing_subscriber::layer::{Context, Layer, SubscriberExt};

use crate::ending::Back;

struct Record {
    level: u8,
    text: String,
}

/// Where the thread that speaks with Python listens. The threads of the SDK never
/// wait for Python, which may be busy.
static RECORDS: Mutex<Option<Sender<Record>>> = Mutex::new(None);

/// Begins to log in this process.
pub(crate) fn start(py: Python<'_>) -> PyResult<()> {
    // Not in the thread: Python fails when `logging` is imported during a fork.
    let logger = py
        .import("logging")?
        .call_method1("getLogger", ("cokuyo",))?;
    let logger = logger.unbind();
    let (sender, records) = channel();
    std::thread::Builder::new()
        .name("cokuyo-logs".to_owned())
        .spawn(move || tell(&records, &logger))?;
    let mut current = RECORDS.lock().unwrap_or_else(PoisonError::into_inner);
    match current.replace(sender) {
        // It is of the process that this one forked, whose thread is not here.
        Some(before) => std::mem::forget(before),
        None => {
            let subscriber = tracing_subscriber::registry().with(ToPython);
            tracing::subscriber::set_global_default(subscriber)
                .map_err(|error| PyRuntimeError::new_err(error.to_string()))?;
        }
    }
    Ok(())
}

/// Gives each record to Python, until Python ends.
fn tell(records: &Receiver<Record>, logger: &Py<PyAny>) {
    for Record { level, text } in records {
        let Some(_back) = Back::new() else {
            return;
        };
        let told = Python::try_attach(|py| {
            let told = logger.call_method1(py, "log", (level, "%s", text));
            if let Err(error) = told {
                error.write_unraisable(py, None);
            }
        });
        if told.is_none() {
            return;
        }
    }
}

struct ToPython;

impl<S: Subscriber> Layer<S> for ToPython {
    fn enabled(&self, metadata: &Metadata<'_>, _: Context<'_, S>) -> bool {
        metadata.target().starts_with("cokuyo") && *metadata.level() <= Level::DEBUG
    }

    fn on_event(&self, event: &Event<'_>, _: Context<'_, S>) {
        let level = match *event.metadata().level() {
            Level::ERROR => 40,
            Level::WARN => 30,
            Level::INFO => 20,
            _ => 10,
        };
        let mut text = Text::default();
        event.record(&mut text);
        let text = text.message + &text.fields;
        let records = RECORDS.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(records) = &*records {
            // It fails when Python has ended, and nobody can be told.
            let _ = records.send(Record { level, text });
        }
    }
}

#[derive(Default)]
struct Text {
    message: String,
    fields: String,
}

impl Visit for Text {
    fn record_debug(&mut self, field: &Field, value: &dyn fmt::Debug) {
        // Writing to a text does not fail.
        let _ = match field.name() {
            "message" => write!(self.message, "{value:?}"),
            name => write!(self.fields, ", {name}: {value:?}"),
        };
    }
}
