//! What a program follows.

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use cokuyo::{Error, EveryNews, Following, FollowingEvery, News};
use pyo3::prelude::*;
use tokio::sync::{Mutex, watch};
use tokio::time::timeout;

use crate::convert::{every_news, news};
use crate::ending::detached;
use crate::errors::error;
use crate::runtime::{Engine, seconds};

/// What gives news.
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

    fn is_closed(&self) -> bool {
        *self.closed.borrow()
    }

    async fn take(&self) -> Result<Option<F::News>, Error> {
        match self.following.lock().await.as_mut() {
            Some(following) => following.next().await.map(Some),
            None => Ok(None),
        }
    }

    /// The next news, or `None` when it is closed or there are none in time.
    fn next<T>(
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
