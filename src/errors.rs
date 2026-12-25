//! The errors, as the exceptions of `cokuyo._errors`.

use cokuyo::{Error, ServerError, Target, VariableRef};
use pyo3::prelude::*;
use pyo3::types::{PyTuple, PyType};

use crate::convert::name;

/// An exception of a class of `cokuyo._errors`.
fn raised<'py>(
    py: Python<'py>,
    class: &str,
    arguments: impl IntoPyObject<'py, Target = PyTuple, Output = Bound<'py, PyTuple>, Error = PyErr>,
) -> PyResult<Bound<'py, PyAny>> {
    let class = py.import("cokuyo._errors")?.getattr(class)?;
    class
        .cast_into::<PyType>()?
        .call1(arguments.into_pyobject(py)?)
}

pub(crate) fn invalid(py: Python<'_>, why: &str) -> PyErr {
    either(raised(py, "InvalidError", (why,)))
}

pub(crate) fn closed(py: Python<'_>, why: &str) -> PyErr {
    either(raised(py, "ClosedError", (why,)))
}

/// The exception, or why there is none.
fn either(exception: PyResult<Bound<'_, PyAny>>) -> PyErr {
    exception.map_or_else(|error| error, PyErr::from_value)
}

/// To raise it.
pub(crate) fn error(py: Python<'_>, error: &Error) -> PyErr {
    either(exception(py, error))
}

/// To show it.
pub(crate) fn exception<'py>(py: Python<'py>, error: &Error) -> PyResult<Bound<'py, PyAny>> {
    let text = error.to_string();
    let class = match error {
        Error::Server(error) => return server_error(py, error),
        Error::Variables(refused) => return refused_variables(py, text, refused),
        Error::Untrusted(fingerprint) => {
            return raised(py, "UntrustedError", (text, fingerprint.to_string()));
        }
        Error::SessionEnded(error) => {
            let answer = server_error(py, error)?;
            return raised(py, "SessionEndedError", (text, answer));
        }
        Error::WriteUnknown => "WriteUnknownError",
        Error::NotConnected(_) => "NotConnectedError",
        Error::Timeout => "NoAnswerError",
        Error::Invalid(_) => "InvalidError",
        Error::NotUnderstood(_) => "NotUnderstoodError",
        Error::Replaced => "ReplacedError",
        Error::NothingLeft => "NothingLeftError",
        Error::Closed => "ClosedError",
        _ => "Error",
    };
    raised(py, class, (text,))
}

pub(crate) fn refused_variables<'py>(
    py: Python<'py>,
    text: String,
    refused: &[(VariableRef, ServerError)],
) -> PyResult<Bound<'py, PyAny>> {
    let refused = refused
        .iter()
        .map(|(variable, error)| Ok((name(py, variable)?, server_error(py, error)?)))
        .collect::<PyResult<Vec<_>>>()?;
    raised(py, "VariablesError", (text, PyTuple::new(py, refused)?))
}

pub(crate) fn refused_alarms<'py>(
    py: Python<'py>,
    refused: &[(u64, ServerError)],
) -> PyResult<Bound<'py, PyAny>> {
    let first = refused.first().map(|(id, why)| format!("{id}: {why}"));
    let first = first.unwrap_or_default();
    let text = match refused.len() {
        1 => format!("an alarm is refused: {first}"),
        count => format!("{count} alarms are refused: {first}"),
    };
    let refused = refused
        .iter()
        .map(|(id, error)| Ok((*id, server_error(py, error)?)))
        .collect::<PyResult<Vec<_>>>()?;
    raised(py, "AlarmsError", (text, PyTuple::new(py, refused)?))
}

pub(crate) fn server_error<'py>(
    py: Python<'py>,
    error: &ServerError,
) -> PyResult<Bound<'py, PyAny>> {
    let target = match &error.target {
        Some(Target::Variable(id)) => Some(id.into_pyobject(py)?.into_any()),
        Some(Target::Path(text) | Target::Field(text)) => Some(text.into_pyobject(py)?.into_any()),
        _ => None,
    };
    let items = error
        .items
        .iter()
        .map(|(position, error)| Ok((*position, server_error(py, error)?)))
        .collect::<PyResult<Vec<_>>>()?;
    let arguments = (
        error.to_string(),
        error.code.as_str_name(),
        &error.message,
        target,
        error.is_retryable,
        error.retry_after,
        PyTuple::new(py, items)?,
    );
    raised(py, "ServerError", arguments)
}
