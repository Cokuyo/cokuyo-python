//! What a program follows.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, PoisonError};

use cokuyo::{
    Command, CommandNews, Error, Event, EventPages, EveryNews, Following, FollowingEvery,
    HistoryFile, HistoryValues, News, Past, TakingCommands,
};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};
use tokio::sync::{Mutex, watch};
use tokio::time::timeout;

use crate::convert::{command_news, every_news, news, past};
use crate::ending::detached;
use crate::errors::{error, invalid};
use crate::events::events;
use crate::runtime::{Engine, seconds};

/// What gives news, or parts, one after another.
pub(crate) trait Follows: Send + 'static {
    type News: Send;

    fn next(&mut self) -> impl Future<Output = Result<Self::News, Error>> + Send;
}

impl Follows for Following {
    type News = News;

    async fn next(&mut self) -> Result<News, Error> {
        self.next().await
    }
}

impl Follows for FollowingEvery {
    /// With the last batch that it completes.
    type News = (EveryNews, u64);

    async fn next(&mut self) -> Result<Self::News, Error> {
        let news = self.next().await?;
        Ok((news, self.last_seq()))
    }
}

impl Follows for HistoryValues {
    /// `None` after the last page.
    type News = Option<Past>;

    async fn next(&mut self) -> Result<Self::News, Error> {
        self.next().await
    }
}

impl Follows for HistoryFile {
    /// `None` at the end.
    type News = Option<Vec<u8>>;

    async fn next(&mut self) -> Result<Self::News, Error> {
        self.next().await
    }
}

impl Follows for TakingCommands {
    type News = CommandNews;

    async fn next(&mut self) -> Result<CommandNews, Error> {
        self.next().await
    }
}

impl Follows for EventPages {
    /// `None` after the last page.
    type News = Option<Vec<Event>>;

    async fn next(&mut self) -> Result<Self::News, Error> {
        self.next().await
    }
}

/// Something that is closed with its client.
pub(crate) trait Close: Send + Sync {
    fn close(&self);
}

/// Something followed, until it is closed.
pub(crate) struct Followed<F> {
    engine: &'static Engine,
    /// `None` once it is closed. Only one thread at a time waits for its news.
    following: Mutex<Option<F>>,
    closed: watch::Sender<bool>,
}

impl<F: Follows> Followed<F> {
    pub(crate) fn new(engine: &'static Engine, following: F) -> Arc<Self> {
        Arc::new(Self {
            engine,
            following: Mutex::new(Some(following)),
            closed: watch::Sender::new(false),
        })
    }

    pub(crate) fn is_closed(&self) -> bool {
        *self.closed.borrow()
    }

    async fn take(&self) -> Result<Option<F::News>, Error> {
        match self.following.lock().await.as_mut() {
            Some(following) => following.next().await.map(Some),
            None => Ok(None),
        }
    }

    /// The next news, or `None` when it is closed or there are none in time.
    pub(crate) fn next<T>(
        &self,
        py: Python<'_>,
        wait: Option<f64>,
        then: impl FnOnce(F::News) -> PyResult<T>,
    ) -> PyResult<Option<T>> {
        let wait = wait.map(|wait| seconds(py, wait)).transpose()?;
        let mut closed = self.closed.subscribe();
        let news = async {
            tokio::select! {
                biased;
                _ = closed.wait_for(|closed| *closed) => Ok(None),
                news = self.take() => news,
            }
        };
        let news = async {
            match wait {
                Some(wait) => timeout(wait, news).await.unwrap_or(Ok(None)),
                None => news.await,
            }
        };
        self.engine.wait(py, news, |news| {
            let news = news.map_err(|why| error(py, &why))?;
            news.map(then).transpose()
        })
    }
}

impl<F: Follows> Close for Followed<F> {
    fn close(&self) {
        // In a process that was forked, whoever has the lock is not there.
        if self.engine.is_here() {
            self.closed.send_replace(true);
            self.following.blocking_lock().take();
        }
    }
}

impl<F> Drop for Followed<F> {
    fn drop(&mut self) {
        self.engine.drop(self.following.get_mut().take());
    }
}

#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeFollowing(pub(crate) Arc<Followed<Following>>);

#[pymethods]
impl NativeFollowing {
    fn next<'py>(
        &self,
        py: Python<'py>,
        timeout: Option<f64>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        self.0.next(py, timeout, |next| news(py, next))
    }

    fn is_closed(&self) -> bool {
        self.0.is_closed()
    }

    fn close(&self, py: Python<'_>) {
        detached(py, || self.0.close());
    }
}

#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeFollowingEvery {
    pub(crate) followed: Arc<Followed<FollowingEvery>>,
    /// It is known also while another thread waits for the news.
    pub(crate) last_seq: AtomicU64,
}

#[pymethods]
impl NativeFollowingEvery {
    fn next<'py>(
        &self,
        py: Python<'py>,
        timeout: Option<f64>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        self.followed.next(py, timeout, |(next, last_seq)| {
            let next = every_news(py, next)?;
            self.last_seq.store(last_seq, Ordering::Release);
            Ok(next)
        })
    }

    fn last_seq(&self) -> u64 {
        self.last_seq.load(Ordering::Acquire)
    }

    fn is_closed(&self) -> bool {
        self.followed.is_closed()
    }

    fn close(&self, py: Python<'_>) {
        detached(py, || self.followed.close());
    }
}

/// `next` gives `None` at the end, and when it is closed.
#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeHistoryValues(pub(crate) Arc<Followed<HistoryValues>>);

#[pymethods]
impl NativeHistoryValues {
    fn next<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyAny>>> {
        let page = self
            .0
            .next(py, None, |page| page.map(|page| past(py, page)).transpose())?;
        Ok(page.flatten())
    }

    fn is_closed(&self) -> bool {
        self.0.is_closed()
    }

    fn close(&self, py: Python<'_>) {
        detached(py, || self.0.close());
    }
}

/// As [`NativeHistoryValues`].
#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeHistoryFile(pub(crate) Arc<Followed<HistoryFile>>);

#[pymethods]
impl NativeHistoryFile {
    fn next<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyBytes>>> {
        let part = self.0.next(
            py,
            None,
            |part| Ok(part.map(|part| PyBytes::new(py, &part))),
        )?;
        Ok(part.flatten())
    }

    fn is_closed(&self) -> bool {
        self.0.is_closed()
    }

    fn close(&self, py: Python<'_>) {
        detached(py, || self.0.close());
    }
}

#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeCommands {
    pub(crate) engine: &'static Engine,
    pub(crate) followed: Arc<Followed<TakingCommands>>,
}

#[pymethods]
impl NativeCommands {
    fn next<'py>(
        &self,
        py: Python<'py>,
        timeout: Option<f64>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        let then = |next| command_news(py, self.engine, next);
        self.followed.next(py, timeout, then)
    }

    fn is_closed(&self) -> bool {
        self.followed.is_closed()
    }

    fn close(&self, py: Python<'_>) {
        detached(py, || self.followed.close());
    }
}

/// A command, until it is answered.
#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeCommand {
    engine: &'static Engine,
    command: std::sync::Mutex<Option<Command>>,
}

impl NativeCommand {
    pub(crate) fn new(engine: &'static Engine, command: Command) -> Self {
        Self {
            engine,
            command: std::sync::Mutex::new(Some(command)),
        }
    }
}

impl Drop for NativeCommand {
    fn drop(&mut self) {
        let command = self.command.get_mut();
        let command = command.unwrap_or_else(PoisonError::into_inner);
        self.engine.drop(command.take());
    }
}

#[pymethods]
impl NativeCommand {
    /// The device took it, or did not for this reason.
    fn answer(&self, py: Python<'_>, failure: Option<String>) -> PyResult<()> {
        let command = self.command.lock();
        let command = command.unwrap_or_else(PoisonError::into_inner).take();
        let command = command.ok_or_else(|| invalid(py, "the command is answered already"))?;
        let answer = async {
            match failure {
                None => command.applied().await,
                Some(why) => command.failed(why).await,
            }
        };
        self.engine
            .wait(py, answer, |done| done.map_err(|why| error(py, &why)))
    }
}

/// As [`NativeHistoryValues`].
#[pyclass(frozen, module = "cokuyo._native")]
pub(crate) struct NativeEventPages(pub(crate) Arc<Followed<EventPages>>);

#[pymethods]
impl NativeEventPages {
    fn next<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyTuple>>> {
        let page = self.0.next(py, None, |page| {
            page.map(|page| events(py, page)).transpose()
        })?;
        Ok(page.flatten())
    }

    fn is_closed(&self) -> bool {
        self.0.is_closed()
    }

    fn close(&self, py: Python<'_>) {
        detached(py, || self.0.close());
    }
}
