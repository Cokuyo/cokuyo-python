//! The client.

use std::sync::atomic::AtomicU64;
use std::sync::{Arc, Mutex, PoisonError, Weak};
use std::time::{Duration, UNIX_EPOCH};

use cokuyo::{Client, Connection, History, HistoryFormat, Login};
use pyo3::prelude::*;

use crate::convert::{Name, NewData, past, reading, stored};
use crate::ending::detached;
use crate::errors::{closed, error, exception, invalid, refused_variables};
use crate::follow::{
    Close, Followed, Follows, NativeFollowing, NativeFollowingEvery, NativeHistoryFile,
    NativeHistoryValues,
};
use crate::runtime::{Engine, seconds};

#[pyfunction]
pub(crate) fn connect(
    py: Python<'_>,
    address: String,
    token: Option<String>,
    email: Option<String>,
    password: Option<String>,
    authorities: Option<Vec<u8>>,
    key: Option<&str>,
) -> PyResult<NativeClient> {
    let login = match (token, email, password) {
        (Some(token), None, None) => Login::service_token(token),
        (None, Some(email), Some(password)) => Login::password(email, password),
        _ => return Err(invalid(py, "it is not a way to log in")),
    };
    let mut builder = Client::builder(address);
    if let Some(pem) = authorities {
        builder = builder.trust_authorities(pem);
    }
    if let Some(key) = key {
        builder = builder.trust_key(key.parse().map_err(|why| error(py, &why))?);
    }
    let engine = Engine::of_this_process(py)?;
    engine.wait(py, builder.connect(login), |client| {
        Ok(NativeClient {
            engine,
            client: Mutex::new(Some(client.map_err(|why| error(py, &why))?)),
            followed: Mutex::default(),
        })
    })
}

#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeClient {
    engine: &'static Engine,
    /// `None` once it is closed.
    client: Mutex<Option<Client>>,
    /// What it follows, to close it with the client.
    followed: Mutex<Vec<Weak<dyn Close>>>,
}

impl NativeClient {
    fn client(&self, py: Python<'_>) -> PyResult<Client> {
        let client = self.client.lock().unwrap_or_else(PoisonError::into_inner);
        client
            .clone()
            .ok_or_else(|| closed(py, "the client is closed"))
    }

    fn followed<F: Follows>(&self, following: F) -> Arc<Followed<F>> {
        let new = Followed::new(self.engine, following);
        let weak = Arc::downgrade(&new);
        let mut all = self.followed.lock().unwrap_or_else(PoisonError::into_inner);
        all.retain(|one| one.strong_count() > 0);
        all.push(weak);
        new
    }
}

impl Drop for NativeClient {
    fn drop(&mut self) {
        let client = self
            .client
            .get_mut()
            .unwrap_or_else(PoisonError::into_inner);
        self.engine.drop(client.take());
    }
}

fn names(variables: Vec<Name>) -> Vec<cokuyo::VariableRef> {
    variables.into_iter().map(|Name(name)| name).collect()
}

fn in_range(
    client: &Client,
    variables: Vec<Name>,
    start: String,
    end: Option<String>,
    time_zone: Option<String>,
) -> History<'_> {
    let mut history = client.history(names(variables), start);
    if let Some(end) = end {
        history = history.until(end);
    }
    if let Some(time_zone) = time_zone {
        history = history.time_zone(time_zone);
    }
    history
}

#[pymethods]
impl NativeClient {
    fn read<'py>(
        &self,
        py: Python<'py>,
        variables: Vec<Name>,
        give_up_after: Option<f64>,
    ) -> PyResult<Vec<Bound<'py, PyAny>>> {
        let client = self.client(py)?;
        let variables = names(variables);
        let mut read = client.read(&variables);
        if let Some(patience) = give_up_after {
            read = read.give_up_after(seconds(py, patience)?);
        }
        self.engine.wait(py, read.into_future(), |answers| {
            let answers = answers.map_err(|why| error(py, &why))?;
            let mut readings = Vec::with_capacity(answers.len());
            let mut refused = Vec::new();
            for (variable, answer) in variables.iter().zip(answers) {
                match answer {
                    Ok(answer) => readings.push(reading(py, variable, answer)?),
                    Err(error) => refused.push((variable.clone(), error)),
                }
            }
            if let Some((first, why)) = refused.first() {
                let text = match refused.len() {
                    1 => format!("a variable cannot be read: {first}: {why}"),
                    count => format!("{count} variables cannot be read: {first}: {why}"),
                };
                let error = refused_variables(py, text, &refused)?;
                return Err(PyErr::from_value(error));
            }
            Ok(readings)
        })
    }

    fn write<'py>(
        &self,
        py: Python<'py>,
        values: Vec<(Name, NewData)>,
        time_us: Option<i64>,
        give_up_after: Option<f64>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client(py)?;
        let values = values
            .into_iter()
            .map(|(Name(variable), NewData(data))| (variable, data));
        let mut write = client.write_all(values);
        if let Some(micros) = time_us {
            let distance = Duration::from_micros(micros.unsigned_abs());
            let time = if micros < 0 {
                UNIX_EPOCH.checked_sub(distance)
            } else {
                UNIX_EPOCH.checked_add(distance)
            };
            write = write.at(time.ok_or_else(|| invalid(py, "the time is too far"))?);
        }
        if let Some(patience) = give_up_after {
            write = write.give_up_after(seconds(py, patience)?);
        }
        self.engine.wait(py, write.into_future(), |done| {
            stored(py, done.map_err(|why| error(py, &why))?)
        })
    }

    fn follow(
        &self,
        py: Python<'_>,
        variables: Vec<Name>,
        interval: Option<f64>,
        give_up_after: Option<f64>,
    ) -> PyResult<NativeFollowing> {
        let client = self.client(py)?;
        let mut follow = client.follow(names(variables));
        if let Some(interval) = interval {
            follow = follow.interval(seconds(py, interval)?);
        }
        if let Some(patience) = give_up_after {
            follow = follow.give_up_after(seconds(py, patience)?);
        }
        self.engine.wait(py, follow.into_future(), |following| {
            let following = following.map_err(|why| error(py, &why))?;
            Ok(NativeFollowing(self.followed(following)))
        })
    }

    fn follow_every(
        &self,
        py: Python<'_>,
        variables: Vec<Name>,
        after: Option<u64>,
        give_up_after: Option<f64>,
    ) -> PyResult<NativeFollowingEvery> {
        let client = self.client(py)?;
        let mut follow = client.follow_every(names(variables));
        if let Some(after) = after {
            follow = follow.after(after);
        }
        if let Some(patience) = give_up_after {
            follow = follow.give_up_after(seconds(py, patience)?);
        }
        self.engine.wait(py, follow.into_future(), |following| {
            let following = following.map_err(|why| error(py, &why))?;
            Ok(NativeFollowingEvery {
                last_seq: AtomicU64::new(following.last_seq()),
                followed: self.followed(following),
            })
        })
    }

    #[allow(clippy::too_many_arguments)]
    fn history<'py>(
        &self,
        py: Python<'py>,
        variables: Vec<Name>,
        start: String,
        end: Option<String>,
        every: Option<String>,
        points: Option<u32>,
        time_zone: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client(py)?;
        let mut history = in_range(&client, variables, start, end, time_zone);
        if let Some(every) = every {
            history = history.every(every);
        }
        if let Some(points) = points {
            history = history.points(points);
        }
        self.engine.wait(py, history.into_future(), |answer| {
            past(py, answer.map_err(|why| error(py, &why))?)
        })
    }

    fn history_values(
        &self,
        py: Python<'_>,
        variables: Vec<Name>,
        start: String,
        end: Option<String>,
        time_zone: Option<String>,
    ) -> PyResult<NativeHistoryValues> {
        let client = self.client(py)?;
        let values = in_range(&client, variables, start, end, time_zone).values();
        Ok(NativeHistoryValues(self.followed(values)))
    }

    #[allow(clippy::too_many_arguments)]
    fn download_history(
        &self,
        py: Python<'_>,
        variables: Vec<Name>,
        start: String,
        end: Option<String>,
        every: Option<String>,
        time_zone: Option<String>,
        format: &str,
    ) -> PyResult<NativeHistoryFile> {
        let format = match format {
            "csv" => HistoryFormat::Csv,
            "parquet" => HistoryFormat::Parquet,
            _ => return Err(invalid(py, "a file is \"csv\" or \"parquet\"")),
        };
        let client = self.client(py)?;
        let mut history = in_range(&client, variables, start, end, time_zone);
        if let Some(every) = every {
            history = history.every(every);
        }
        self.engine.wait(py, history.download(format), |file| {
            let file = file.map_err(|why| error(py, &why))?;
            Ok(NativeHistoryFile(self.followed(file)))
        })
    }

    fn connection<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let (state, why) = match self.client(py)?.connection() {
            Connection::Connecting => ("connecting", None),
            Connection::Open => ("open", None),
            Connection::Lost(why) => ("lost", Some(exception(py, &why)?)),
            _ => ("idle", None),
        };
        let class = py.import("cokuyo._values")?.getattr("Connection")?;
        class.call1((state, why))
    }

    fn log_out(&self, py: Python<'_>) -> PyResult<()> {
        let client = self.client(py)?;
        self.engine.wait(py, client.log_out(), |done| {
            done.map_err(|why| error(py, &why))
        })
    }

    fn close(&self, py: Python<'_>) {
        let client = self
            .client
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        self.engine.drop(client);
        let mut followed = self.followed.lock().unwrap_or_else(PoisonError::into_inner);
        let followed = std::mem::take(&mut *followed);
        detached(py, || {
            for one in followed.iter().filter_map(Weak::upgrade) {
                one.close();
            }
        });
    }
}
