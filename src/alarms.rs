//! The alarms that need attention, between the Rust SDK and `cokuyo._alarms`.

use std::sync::{Arc, Mutex, PoisonError};

use cokuyo::{Acted, ActiveAlarm, AlarmActivation, AlarmNews, Error, FollowingAlarms, ServerError};
use pyo3::prelude::*;
use pyo3::types::PyTuple;

use crate::convert::{each, time, value};
use crate::ending::detached;
use crate::errors::{error, refused_alarms};
use crate::events::{author, short};
use crate::follow::{Close, Followed, Follows};

fn class<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyAny>> {
    py.import("cokuyo._alarms")?.getattr(name)
}

fn alarms(py: Python<'_>, alarms: Vec<ActiveAlarm>) -> PyResult<Bound<'_, PyTuple>> {
    each(py, alarms, |py, alarm| {
        let shelved = alarm.shelved.map(|shelved| {
            let (by, until) = (author(py, shelved.by)?, time(py, shelved.until)?);
            class(py, "AlarmShelving")?.call1((by, until, shelved.reason))
        });
        let out_of_service = alarm
            .out_of_service
            .map(|out| class(py, "AlarmOutOfService")?.call1((author(py, out.by)?, out.reason)));
        class(py, "ActiveAlarm")?.call1((
            alarm.id,
            alarm.variable,
            alarm.path,
            short(alarm.priority.as_str_name(), "ALARM_PRIORITY_"),
            alarm.message,
            alarm.response,
            alarm
                .activation
                .map(|one| activation(py, one))
                .transpose()?,
            shelved.transpose()?,
            out_of_service.transpose()?,
        ))
    })
}

fn activation(py: Python<'_>, activation: AlarmActivation) -> PyResult<Bound<'_, PyAny>> {
    let acknowledged = activation
        .acknowledged
        .map(|one| class(py, "AlarmAcknowledgement")?.call1((author(py, one.by)?, one.comment)));
    class(py, "AlarmActivation")?.call1((
        activation.seq,
        value(py, activation.value)?,
        activation.is_over,
        value(py, activation.returned)?,
        acknowledged.transpose()?,
    ))
}

impl Follows for FollowingAlarms {
    /// With the whole list.
    type News = (AlarmNews, Vec<ActiveAlarm>);

    async fn next(&mut self) -> Result<Self::News, Error> {
        let news = self.next().await?;
        Ok((news, self.list().into_iter().cloned().collect()))
    }
}

#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeFollowingAlarms {
    followed: Arc<Followed<FollowingAlarms>>,
    /// It is known also while another thread waits for the news.
    list: Mutex<Vec<ActiveAlarm>>,
}

impl NativeFollowingAlarms {
    pub(crate) fn new(followed: Arc<Followed<FollowingAlarms>>) -> Self {
        Self {
            followed,
            list: Mutex::default(),
        }
    }
}

#[pymethods]
impl NativeFollowingAlarms {
    fn next<'py>(
        &self,
        py: Python<'py>,
        timeout: Option<f64>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        self.followed.next(py, timeout, |(news, list)| {
            *self.list.lock().unwrap_or_else(PoisonError::into_inner) = list;
            let (changed, gone) = (alarms(py, news.changed)?, alarms(py, news.gone)?);
            class(py, "AlarmNews")?.call1((changed, gone, news.is_current))
        })
    }

    fn list<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let list = self.list.lock();
        let list = list.unwrap_or_else(PoisonError::into_inner).clone();
        alarms(py, list)
    }

    fn is_closed(&self) -> bool {
        self.followed.is_closed()
    }

    fn close(&self, py: Python<'_>) {
        detached(py, || self.followed.close());
    }
}

/// Fails when some were refused.
pub(crate) fn acted(
    py: Python<'_>,
    ids: &[u64],
    done: Result<Vec<Result<Acted, ServerError>>, Error>,
) -> PyResult<()> {
    let done = done.map_err(|why| error(py, &why))?;
    let refused = ids.iter().zip(done);
    let refused = refused.filter_map(|(id, done)| Some((*id, done.err()?)));
    let refused: Vec<_> = refused.collect();
    if refused.is_empty() {
        return Ok(());
    }
    Err(PyErr::from_value(refused_alarms(py, &refused)?))
}
