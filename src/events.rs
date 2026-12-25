//! What happened in the plant, between the Rust SDK and `cokuyo._events`.

use cokuyo::{
    AlarmPriority, ChainProblem, Client, Event, EventAuthor, EventCategory, EventJournal,
    EventObject, Events, Verified,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

use crate::convert::{each, time};
use crate::errors::invalid;

/// Which events, as `cokuyo._client` gives it.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(crate) struct Filter {
    start: Option<String>,
    end: Option<String>,
    time_zone: Option<String>,
    categories: Vec<String>,
    kinds: Vec<String>,
    path: Option<String>,
    min_priority: Option<String>,
    account: Option<u64>,
    integration: Option<u64>,
}

impl Filter {
    pub(crate) fn search<'a>(self, py: Python<'_>, client: &'a Client) -> PyResult<Events<'a>> {
        let categories = self.categories.iter().map(|name| {
            named(py, "category", name, |name| {
                EventCategory::from_str_name(&format!("EVENT_CATEGORY_{name}"))
            })
        });
        let mut events = client
            .events()
            .categories(categories.collect::<PyResult<Vec<_>>>()?)
            .kinds(self.kinds);
        if let Some(start) = self.start {
            events = events.since(start);
        }
        if let Some(end) = self.end {
            events = events.until(end);
        }
        if let Some(time_zone) = self.time_zone {
            events = events.time_zone(time_zone);
        }
        if let Some(path) = self.path {
            events = events.about(path);
        }
        if let Some(priority) = self.min_priority {
            events = events.at_least(priority_named(py, &priority)?);
        }
        if let Some(account) = self.account {
            events = events.by_account(account);
        }
        if let Some(integration) = self.integration {
            events = events.by_integration(integration);
        }
        Ok(events)
    }
}

pub(crate) fn journal(py: Python<'_>, name: &str) -> PyResult<EventJournal> {
    named(py, "journal", name, |name| {
        EventJournal::from_str_name(&format!("EVENT_JOURNAL_{name}"))
    })
}

pub(crate) fn priority_named(py: Python<'_>, name: &str) -> PyResult<AlarmPriority> {
    named(py, "priority", name, |name| {
        AlarmPriority::from_str_name(&format!("ALARM_PRIORITY_{name}"))
    })
}

/// What a program names in lower case.
fn named<T>(
    py: Python<'_>,
    what: &str,
    name: &str,
    find: impl Fn(&str) -> Option<T>,
) -> PyResult<T> {
    let upper = name.to_uppercase();
    let is_name = name == name.to_lowercase() && name != "unspecified";
    find(&upper)
        .filter(|_| is_name)
        .ok_or_else(|| invalid(py, &format!("there is no {what} {name:?}")))
}

/// `EVENT_CATEGORY_ALARM` as `alarm`.
pub(crate) fn short(name: &str, prefix: &str) -> String {
    name.strip_prefix(prefix).unwrap_or(name).to_lowercase()
}

fn class<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyAny>> {
    py.import("cokuyo._events")?.getattr(name)
}

pub(crate) fn events(py: Python<'_>, events: Vec<Event>) -> PyResult<Bound<'_, PyTuple>> {
    let (event_class, loads) = (class(py, "Event")?, py.import("json")?.getattr("loads")?);
    let json = |text: Option<String>| text.map(|text| loads.call1((text,))).transpose();
    each(py, events, |py, event| {
        let fields = PyDict::new(py);
        let category = short(event.category.as_str_name(), "EVENT_CATEGORY_");
        fields.set_item("category", category)?;
        fields.set_item("kind", event.kind)?;
        fields.set_item("time", time(py, event.time)?)?;
        let happened = event.happened.map(|happened| time(py, happened));
        fields.set_item("happened", happened.transpose()?)?;
        fields.set_item("author", author(py, event.author)?)?;
        fields.set_item("path", event.path)?;
        fields.set_item("variable", event.variable)?;
        fields.set_item("folder", event.folder)?;
        fields.set_item("alarm", event.alarm)?;
        let priority = event.priority;
        let priority = priority.map(|one| short(one.as_str_name(), "ALARM_PRIORITY_"));
        fields.set_item("priority", priority)?;
        fields.set_item("message", event.message)?;
        let object = event.object.map(|about| object(py, about));
        fields.set_item("object", object.transpose()?)?;
        fields.set_item("before", json(event.before)?)?;
        fields.set_item("after", json(event.after)?)?;
        fields.set_item("details", json(event.details)?)?;
        fields.set_item("refused", event.refused.map(|code| code.as_str_name()))?;
        fields.set_item("times", event.times)?;
        fields.set_item("failure", event.failure)?;
        fields.set_item("seq", event.seq)?;
        let journal = short(event.journal.as_str_name(), "EVENT_JOURNAL_");
        fields.set_item("journal", journal)?;
        fields.set_item("number", event.number)?;
        fields.set_item("hash", event.hash)?;
        event_class.call((), Some(&fields))
    })
}

pub(crate) fn author(py: Python<'_>, author: EventAuthor) -> PyResult<Bound<'_, PyAny>> {
    class(py, "EventAuthor")?.call1((
        short(author.kind.as_str_name(), "EVENT_AUTHOR_KIND_"),
        author.id,
        author.name,
        short(author.place.as_str_name(), "EVENT_PLACE_"),
        author.address,
        author.place_id,
        author.place_name,
    ))
}

fn object(py: Python<'_>, object: EventObject) -> PyResult<Bound<'_, PyAny>> {
    class(py, "EventObject")?.call1((object.kind, object.id, object.name))
}

pub(crate) fn verified(py: Python<'_>, verified: Verified) -> PyResult<Bound<'_, PyAny>> {
    let problem = |problem: ChainProblem| {
        class(py, "ChainProblem")?.call1((
            short(problem.kind.as_str_name(), "EVENT_CHAIN_PROBLEM_KIND_"),
            problem.first,
            problem.last,
            problem.message,
        ))
    };
    class(py, "Verified")?.call1((
        verified.since,
        verified.entries,
        verified.last,
        verified.last_time.map(|last| time(py, last)).transpose()?,
        verified.problem.map(problem).transpose()?,
    ))
}
