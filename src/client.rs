//! The client.

use std::sync::atomic::AtomicU64;
use std::sync::{Arc, Mutex, PoisonError, Weak};

use cokuyo::{
    ActOnAlarms, Client, ClientBuilder, Connection, Driver, History, HistoryFormat, Login, Publish,
    SeenAlarm, VariableRef,
};
use pyo3::prelude::*;
use pyo3::types::PyTuple;

use crate::alarms::{NativeFollowingAlarms, acted};
use crate::convert::{Name, NewData, NewQuality, moment, past, reading, stored};
use crate::ending::detached;
use crate::errors::{closed, error, exception, invalid, refused_variables};
use crate::events::{Filter, events, journal, priority_named, verified};
use crate::follow::{
    Close, Followed, Follows, NativeCommands, NativeEventPages, NativeFollowing,
    NativeFollowingEvery, NativeHistoryFile, NativeHistoryValues,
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
    let builder = builder(py, address, authorities, key)?;
    let engine = Engine::of_this_process(py)?;
    engine.wait(py, builder.connect(login), |client| {
        let client = client.map_err(|why| error(py, &why))?;
        Ok(NativeClient::new(engine, client, None))
    })
}

#[pyfunction]
pub(crate) fn connect_driver(
    py: Python<'_>,
    address: String,
    token: String,
    authorities: Option<Vec<u8>>,
    key: Option<&str>,
) -> PyResult<NativeClient> {
    let builder = builder(py, address, authorities, key)?;
    let engine = Engine::of_this_process(py)?;
    engine.wait(py, builder.connect_driver(token), |driver| {
        let driver = driver.map_err(|why| error(py, &why))?;
        let client = driver.client().clone();
        Ok(NativeClient::new(engine, client, Some(driver)))
    })
}

fn builder(
    py: Python<'_>,
    address: String,
    authorities: Option<Vec<u8>>,
    key: Option<&str>,
) -> PyResult<ClientBuilder> {
    let mut builder = Client::builder(address);
    if let Some(pem) = authorities {
        builder = builder.trust_authorities(pem);
    }
    if let Some(key) = key {
        builder = builder.trust_key(key.parse().map_err(|why| error(py, &why))?);
    }
    Ok(builder)
}

/// A client, which is of a driver or of an account.
#[derive(Clone)]
struct Connected {
    client: Client,
    driver: Option<Driver>,
}

#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeClient {
    engine: &'static Engine,
    /// `None` once it is closed.
    connected: Mutex<Option<Connected>>,
    /// What it follows, to close it with the client.
    followed: Mutex<Vec<Weak<dyn Close>>>,
}

impl NativeClient {
    fn new(engine: &'static Engine, client: Client, driver: Option<Driver>) -> Self {
        Self {
            engine,
            connected: Mutex::new(Some(Connected { client, driver })),
            followed: Mutex::default(),
        }
    }

    fn connected(&self, py: Python<'_>) -> PyResult<Connected> {
        let connected = self.connected.lock();
        let connected = connected.unwrap_or_else(PoisonError::into_inner);
        connected
            .clone()
            .ok_or_else(|| closed(py, "the client is closed"))
    }

    fn client(&self, py: Python<'_>) -> PyResult<Client> {
        Ok(self.connected(py)?.client)
    }

    fn driver(&self, py: Python<'_>) -> PyResult<Driver> {
        let driver = self.connected(py)?.driver;
        driver.ok_or_else(|| invalid(py, "it is not a driver"))
    }

    /// Publishes something, and waits until it is stored.
    fn wait_for(
        &self,
        py: Python<'_>,
        mut publish: Publish<'_>,
        time_us: Option<i64>,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        if let Some(micros) = time_us {
            publish = publish.at(moment(py, micros)?);
        }
        if let Some(patience) = give_up_after {
            publish = publish.give_up_after(seconds(py, patience)?);
        }
        self.engine.wait(py, publish.into_future(), |done| {
            done.map_err(|why| error(py, &why))
        })
    }

    /// Does something to some alarms.
    fn act(
        &self,
        py: Python<'_>,
        ids: &[u64],
        mut action: ActOnAlarms<'_>,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        if let Some(patience) = give_up_after {
            action = action.give_up_after(seconds(py, patience)?);
        }
        self.engine
            .wait(py, action.into_future(), |done| acted(py, ids, done))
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
        let connected = self
            .connected
            .get_mut()
            .unwrap_or_else(PoisonError::into_inner);
        self.engine.drop(connected.take());
    }
}

fn names(variables: Vec<Name>) -> Vec<cokuyo::VariableRef> {
    variables.into_iter().map(|Name(name)| name).collect()
}

fn file_format(py: Python<'_>, format: &str) -> PyResult<HistoryFormat> {
    match format {
        "csv" => Ok(HistoryFormat::Csv),
        "parquet" => Ok(HistoryFormat::Parquet),
        _ => Err(invalid(py, "a file is \"csv\" or \"parquet\"")),
    }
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
            write = write.at(moment(py, micros)?);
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
        let format = file_format(py, format)?;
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

    fn publish(
        &self,
        py: Python<'_>,
        values: Vec<(Name, NewData)>,
        quality: NewQuality,
        is_late: bool,
        time_us: Option<i64>,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        let driver = self.driver(py)?;
        let values = values
            .into_iter()
            .map(|(Name(variable), NewData(data))| (variable, data));
        let mut publish = driver.publish_all(values).quality(quality.0);
        if is_late {
            publish = publish.late();
        }
        self.wait_for(py, publish, time_us, give_up_after)
    }

    fn set_quality(
        &self,
        py: Python<'_>,
        variables: Vec<Name>,
        quality: NewQuality,
        time_us: Option<i64>,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        let driver = self.driver(py)?;
        let publish = driver.set_quality(names(variables), quality.0);
        self.wait_for(py, publish, time_us, give_up_after)
    }

    fn commands(
        &self,
        py: Python<'_>,
        variables: Vec<Name>,
        give_up_after: Option<f64>,
    ) -> PyResult<NativeCommands> {
        let driver = self.driver(py)?;
        let mut commands = driver.commands(names(variables));
        if let Some(patience) = give_up_after {
            commands = commands.give_up_after(seconds(py, patience)?);
        }
        self.engine.wait(py, commands.into_future(), |commands| {
            let commands = commands.map_err(|why| error(py, &why))?;
            Ok(NativeCommands {
                engine: self.engine,
                followed: self.followed(commands),
            })
        })
    }

    fn follow_alarms(
        &self,
        py: Python<'_>,
        folder: Name,
        min_priority: Option<&str>,
        with_hidden: bool,
        give_up_after: Option<f64>,
    ) -> PyResult<NativeFollowingAlarms> {
        let client = self.client(py)?;
        let mut follow = match folder.0 {
            VariableRef::Id(id) => client.follow_alarms(id),
            VariableRef::Path(path) => client.follow_alarms(path.as_ref()),
        };
        if let Some(priority) = min_priority {
            follow = follow.at_least(priority_named(py, priority)?);
        }
        if with_hidden {
            follow = follow.with_hidden();
        }
        if let Some(patience) = give_up_after {
            follow = follow.give_up_after(seconds(py, patience)?);
        }
        self.engine.wait(py, follow.into_future(), |following| {
            let following = following.map_err(|why| error(py, &why))?;
            Ok(NativeFollowingAlarms::new(self.followed(following)))
        })
    }

    fn acknowledge(
        &self,
        py: Python<'_>,
        alarms: Vec<(u64, u64)>,
        comment: Option<String>,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        let client = self.client(py)?;
        let ids: Vec<_> = alarms.iter().map(|(alarm, _)| *alarm).collect();
        let seen = alarms
            .into_iter()
            .map(|(alarm, seq)| SeenAlarm { alarm, seq });
        let mut action = client.acknowledge(seen);
        if let Some(comment) = comment {
            action = action.comment(comment);
        }
        if let Some(patience) = give_up_after {
            action = action.give_up_after(seconds(py, patience)?);
        }
        self.engine
            .wait(py, action.into_future(), |done| acted(py, &ids, done))
    }

    fn shelve(
        &self,
        py: Python<'_>,
        alarms: Vec<u64>,
        lasts: f64,
        reason: String,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        let client = self.client(py)?;
        let action = client.shelve(alarms.iter().copied(), seconds(py, lasts)?, reason);
        self.act(py, &alarms, action, give_up_after)
    }

    fn unshelve(
        &self,
        py: Python<'_>,
        alarms: Vec<u64>,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        let client = self.client(py)?;
        let action = client.unshelve(alarms.iter().copied());
        self.act(py, &alarms, action, give_up_after)
    }

    fn take_out_of_service(
        &self,
        py: Python<'_>,
        alarms: Vec<u64>,
        reason: String,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        let client = self.client(py)?;
        let action = client.take_out_of_service(alarms.iter().copied(), reason);
        self.act(py, &alarms, action, give_up_after)
    }

    fn put_back_in_service(
        &self,
        py: Python<'_>,
        alarms: Vec<u64>,
        give_up_after: Option<f64>,
    ) -> PyResult<()> {
        let client = self.client(py)?;
        let action = client.put_back_in_service(alarms.iter().copied());
        self.act(py, &alarms, action, give_up_after)
    }

    fn events<'py>(
        &self,
        py: Python<'py>,
        filter: Filter,
        oldest_first: bool,
        limit: usize,
    ) -> PyResult<Bound<'py, PyTuple>> {
        let client = self.client(py)?;
        let mut search = filter.search(py, &client)?.limit(limit);
        if oldest_first {
            search = search.oldest_first();
        }
        self.engine.wait(py, search.into_future(), |found| {
            events(py, found.map_err(|why| error(py, &why))?)
        })
    }

    fn event_pages(
        &self,
        py: Python<'_>,
        filter: Filter,
        oldest_first: bool,
    ) -> PyResult<NativeEventPages> {
        let client = self.client(py)?;
        let mut search = filter.search(py, &client)?;
        if oldest_first {
            search = search.oldest_first();
        }
        Ok(NativeEventPages(self.followed(search.pages())))
    }

    fn download_events(
        &self,
        py: Python<'_>,
        filter: Filter,
        format: &str,
    ) -> PyResult<NativeHistoryFile> {
        let format = file_format(py, format)?;
        let client = self.client(py)?;
        let search = filter.search(py, &client)?;
        self.engine.wait(py, search.download(format), |file| {
            let file = file.map_err(|why| error(py, &why))?;
            Ok(NativeHistoryFile(self.followed(file)))
        })
    }

    fn verify_events<'py>(
        &self,
        py: Python<'py>,
        journal_name: &str,
        since: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let client = self.client(py)?;
        let mut verify = client.verify_events(journal(py, journal_name)?);
        if let Some(since) = since {
            verify = verify.since(since);
        }
        self.engine.wait(py, verify.into_future(), |answer| {
            verified(py, answer.map_err(|why| error(py, &why))?)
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
        let connected = self
            .connected
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        self.engine.drop(connected);
        let mut followed = self.followed.lock().unwrap_or_else(PoisonError::into_inner);
        let followed = std::mem::take(&mut *followed);
        detached(py, || {
            for one in followed.iter().filter_map(Weak::upgrade) {
                one.close();
            }
        });
    }
}
