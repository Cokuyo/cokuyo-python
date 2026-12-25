//! Between the values of the SDK and those of `cokuyo._values`.

use std::time::{Duration, SystemTime, UNIX_EPOCH};

use cokuyo::{
    Batch, Change, CommandNews, Data, EveryNews, HistoryInterval, HistorySeries, News, Past,
    Quality, Reading, Reason, Stored, Value, VariableRef,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyFloat, PyInt, PyString, PyTuple};

use crate::errors::{invalid, server_error};
use crate::follow::NativeCommand;
use crate::runtime::Engine;

/// The classes, found only once, since a program may take many changes.
struct Classes {
    batch: Py<PyAny>,
    change: Py<PyAny>,
    command: Py<PyAny>,
    gap: Py<PyAny>,
    history_gap: Py<PyAny>,
    history_interval: Py<PyAny>,
    history_series: Py<PyAny>,
    lost: Py<PyAny>,
    past: Py<PyAny>,
    reading: Py<PyAny>,
    start: Py<PyAny>,
    stored: Py<PyAny>,
    update: Py<PyAny>,
    value: Py<PyAny>,
    good: Py<PyAny>,
    uncertain: Py<PyAny>,
    bad: Py<PyAny>,
    /// `timedelta`, and the beginning of 1970.
    delta: Py<PyAny>,
    epoch: Py<PyAny>,
}

fn classes(py: Python<'_>) -> PyResult<&'static Classes> {
    static CLASSES: PyOnceLock<Classes> = PyOnceLock::new();
    CLASSES.get_or_try_init(py, || {
        let module = py.import("cokuyo._values")?;
        let class = |name: &str| module.getattr(name).map(Bound::unbind);
        let history = py.import("cokuyo._history")?;
        let of_history = |name: &str| history.getattr(name).map(Bound::unbind);
        let quality = module.getattr("Quality")?;
        let quality = |name: &str| quality.getattr(name).map(Bound::unbind);
        Ok(Classes {
            batch: class("Batch")?,
            change: class("Change")?,
            command: class("Command")?,
            gap: class("Gap")?,
            history_gap: of_history("HistoryGap")?,
            history_interval: of_history("HistoryInterval")?,
            history_series: of_history("HistorySeries")?,
            lost: class("Lost")?,
            past: of_history("Past")?,
            reading: class("Reading")?,
            start: class("Start")?,
            stored: class("Stored")?,
            update: class("Update")?,
            value: class("Value")?,
            good: quality("GOOD")?,
            uncertain: quality("UNCERTAIN")?,
            bad: quality("BAD")?,
            delta: py.import("datetime")?.getattr("timedelta")?.unbind(),
            epoch: class("EPOCH")?,
        })
    })
}

/// A variable, as the program names it.
pub(crate) struct Name(pub(crate) VariableRef);

impl<'py> FromPyObject<'_, 'py> for Name {
    type Error = PyErr;

    fn extract(object: Borrowed<'_, 'py, PyAny>) -> PyResult<Self> {
        if object.is_instance_of::<PyInt>() && !object.is_instance_of::<PyBool>() {
            return Ok(Self(object.extract::<u64>()?.into()));
        }
        if object.is_instance_of::<PyString>() {
            return Ok(Self(object.extract::<String>()?.into()));
        }
        let kind = object.get_type().name()?;
        let message = format!("a variable is named by its path or its id, not by a {kind}");
        Err(PyTypeError::new_err(message))
    }
}

/// The data of a value to write.
pub(crate) struct NewData(pub(crate) Data);

impl<'py> FromPyObject<'_, 'py> for NewData {
    type Error = PyErr;

    fn extract(object: Borrowed<'_, 'py, PyAny>) -> PyResult<Self> {
        // To Python, a bool is also an int.
        Ok(Self(if object.is_instance_of::<PyBool>() {
            Data::Bool(object.extract()?)
        } else if object.is_instance_of::<PyInt>() {
            Data::Int(object.extract()?)
        } else if object.is_instance_of::<PyFloat>() {
            Data::Float(object.extract()?)
        } else {
            Data::Text(object.extract()?)
        }))
    }
}

/// The quality to publish: the text of a `Quality` and the name of its reason.
pub(crate) struct NewQuality(pub(crate) Quality);

impl<'py> FromPyObject<'_, 'py> for NewQuality {
    type Error = PyErr;

    fn extract(object: Borrowed<'_, 'py, PyAny>) -> PyResult<Self> {
        let (quality, reason): (String, Option<String>) = object.extract()?;
        let py = object.py();
        let reason = match reason {
            None => None,
            Some(name) => match Reason::from_str_name(&format!("REASON_{name}")) {
                None | Some(Reason::Unspecified) => {
                    return Err(invalid(py, &format!("there is no reason {name:?}")));
                }
                reason => reason,
            },
        };
        match quality.as_str() {
            "good" if reason.is_none() => Ok(Self(Quality::Good)),
            "good" => Err(invalid(py, "a good quality needs no reason")),
            "uncertain" => Ok(Self(Quality::Uncertain(reason))),
            "bad" => Ok(Self(Quality::Bad(reason))),
            _ => Err(invalid(py, &format!("{quality:?} is not a quality"))),
        }
    }
}

/// A time, from the microseconds since 1970.
pub(crate) fn moment(py: Python<'_>, micros: i64) -> PyResult<SystemTime> {
    let distance = Duration::from_micros(micros.unsigned_abs());
    let time = if micros < 0 {
        UNIX_EPOCH.checked_sub(distance)
    } else {
        UNIX_EPOCH.checked_add(distance)
    };
    time.ok_or_else(|| invalid(py, "the time is too far"))
}

pub(crate) fn name<'py>(py: Python<'py>, variable: &VariableRef) -> PyResult<Bound<'py, PyAny>> {
    match variable {
        VariableRef::Id(id) => id.into_bound_py_any(py),
        VariableRef::Path(path) => path.as_ref().into_bound_py_any(py),
    }
}

/// The nearest time that Python has, whose years go from 1 to 9999.
pub(crate) fn time(py: Python<'_>, time: SystemTime) -> PyResult<Bound<'_, PyAny>> {
    const FIRST: i64 = -62_135_596_800_000_000;
    const LAST: i64 = 253_402_300_799_999_999;
    const SECOND: i64 = 1_000_000;
    let micros = match time.duration_since(UNIX_EPOCH) {
        Ok(after) => i64::try_from(after.as_micros()).unwrap_or(LAST),
        Err(before) => i64::try_from(before.duration().as_micros()).map_or(FIRST, |before| -before),
    };
    let micros = micros.clamp(FIRST, LAST);
    let since = classes(py)?.delta.bind(py).call1((
        0,
        micros.div_euclid(SECOND),
        micros.rem_euclid(SECOND),
    ))?;
    classes(py)?.epoch.bind(py).add(since)
}

fn data(py: Python<'_>, data: Data) -> PyResult<Bound<'_, PyAny>> {
    match data {
        Data::Int(data) => data.into_bound_py_any(py),
        Data::Float(data) => data.into_bound_py_any(py),
        Data::Bool(data) => data.into_bound_py_any(py),
        Data::Text(data) => data.into_bound_py_any(py),
    }
}

/// A quality, and why it is so.
fn quality(
    py: Python<'_>,
    quality: Quality,
) -> PyResult<(&'static Py<PyAny>, Option<&'static str>)> {
    let classes = classes(py)?;
    let (quality, reason) = match quality {
        Quality::Good => (&classes.good, None),
        Quality::Uncertain(reason) => (&classes.uncertain, reason),
        Quality::Bad(reason) => (&classes.bad, reason),
    };
    let reason = reason.map(|reason| {
        let name = reason.as_str_name();
        name.strip_prefix("REASON_").unwrap_or(name)
    });
    Ok((quality, reason))
}

pub(crate) fn value<'py>(
    py: Python<'py>,
    value: Option<Value>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let Some(value) = value else {
        return Ok(None);
    };
    let (quality, reason) = quality(py, value.quality)?;
    let arguments = (
        data(py, value.data)?,
        time(py, value.time)?,
        quality,
        reason,
    );
    classes(py)?.value.bind(py).call1(arguments).map(Some)
}

/// Each of some things as Python has it, in a tuple.
pub(crate) fn each<'py, T>(
    py: Python<'py>,
    all: Vec<T>,
    one: impl Fn(Python<'py>, T) -> PyResult<Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyTuple>> {
    let all = all.into_iter().map(|of_it| one(py, of_it));
    PyTuple::new(py, all.collect::<PyResult<Vec<_>>>()?)
}

pub(crate) fn past(py: Python<'_>, past: Past) -> PyResult<Bound<'_, PyAny>> {
    let arguments = (
        each(py, past.series, series)?,
        past.interval,
        past.since.map(|since| time(py, since)).transpose()?,
        each(py, past.gaps, |py, gap| {
            let arguments = (time(py, gap.from)?, time(py, gap.to)?);
            classes(py)?.history_gap.bind(py).call1(arguments)
        })?,
        time(py, past.from)?,
        time(py, past.to)?,
        past.time_zone,
    );
    classes(py)?.past.bind(py).call1(arguments)
}

fn series(py: Python<'_>, series: HistorySeries) -> PyResult<Bound<'_, PyAny>> {
    let values = series
        .values
        .into_iter()
        .map(|of_it| value(py, Some(of_it)));
    let arguments = (
        series.id,
        series.path,
        value(py, series.before)?,
        PyTuple::new(py, values.collect::<PyResult<Vec<_>>>()?)?,
        each(py, series.intervals, interval)?,
    );
    classes(py)?.history_series.bind(py).call1(arguments)
}

fn interval(py: Python<'_>, interval: HistoryInterval) -> PyResult<Bound<'_, PyAny>> {
    let known = |known: Option<Data>| known.map(|known| data(py, known)).transpose();
    let (quality, reason) = quality(py, interval.quality)?;
    let arguments = (
        time(py, interval.start)?,
        time(py, interval.end)?,
        interval.changes,
        interval.valued,
        interval.good,
        interval.average,
        known(interval.min)?,
        known(interval.max)?,
        known(interval.last)?,
        quality,
        reason,
    );
    classes(py)?.history_interval.bind(py).call1(arguments)
}

pub(crate) fn reading<'py>(
    py: Python<'py>,
    variable: &VariableRef,
    reading: Reading,
) -> PyResult<Bound<'py, PyAny>> {
    let arguments = (name(py, variable)?, reading.id, value(py, reading.value)?);
    classes(py)?.reading.bind(py).call1(arguments)
}

pub(crate) fn stored(py: Python<'_>, stored: Stored) -> PyResult<Bound<'_, PyAny>> {
    let arguments = (stored.seq, stored.write_id);
    classes(py)?.stored.bind(py).call1(arguments)
}

fn lost<'py>(
    py: Python<'py>,
    variable: &VariableRef,
    error: &cokuyo::ServerError,
) -> PyResult<Bound<'py, PyAny>> {
    let arguments = (name(py, variable)?, server_error(py, error)?);
    classes(py)?.lost.bind(py).call1(arguments)
}

pub(crate) fn news(py: Python<'_>, news: News) -> PyResult<Bound<'_, PyAny>> {
    match news {
        News::Value {
            name: variable,
            reading,
            is_current,
            ..
        } => {
            let value = value(py, reading.value)?;
            let arguments = (name(py, &variable)?, reading.id, value, is_current);
            classes(py)?.update.bind(py).call1(arguments)
        }
        News::Lost { name, error, .. } => lost(py, &name, &error),
    }
}

pub(crate) fn every_news(py: Python<'_>, news: EveryNews) -> PyResult<Bound<'_, PyAny>> {
    match news {
        EveryNews::Start(readings) => {
            let readings = readings
                .into_iter()
                .map(|(variable, of_it)| reading(py, &variable, of_it))
                .collect::<PyResult<Vec<_>>>()?;
            let arguments = (PyTuple::new(py, readings)?,);
            classes(py)?.start.bind(py).call1(arguments)
        }
        EveryNews::Batch(Batch {
            seq,
            server_time,
            changes,
            ..
        }) => {
            let changes = changes
                .into_iter()
                .map(|of_it| change(py, of_it))
                .collect::<PyResult<Vec<_>>>()?;
            let arguments = (seq, time(py, server_time)?, PyTuple::new(py, changes)?);
            classes(py)?.batch.bind(py).call1(arguments)
        }
        EveryNews::Gap { through_seq, .. } => classes(py)?.gap.bind(py).call1((through_seq,)),
        EveryNews::Lost { name, error, .. } => lost(py, &name, &error),
    }
}

pub(crate) fn command_news<'py>(
    py: Python<'py>,
    engine: &'static Engine,
    news: CommandNews,
) -> PyResult<Bound<'py, PyAny>> {
    match news {
        CommandNews::Command(command) => {
            let value = value(py, Some(command.value.clone()))?;
            let (name, id) = (name(py, &command.name)?, command.id);
            let native = NativeCommand::new(engine, command);
            let arguments = (name, id, value, native);
            classes(py)?.command.bind(py).call1(arguments)
        }
        CommandNews::Lost { name, error, .. } => lost(py, &name, &error),
    }
}

fn change(py: Python<'_>, change: Change) -> PyResult<Bound<'_, PyAny>> {
    let arguments = (
        name(py, &change.name)?,
        change.id,
        value(py, change.value)?,
        change.write_id,
        change.is_late,
    );
    classes(py)?.change.bind(py).call1(arguments)
}
