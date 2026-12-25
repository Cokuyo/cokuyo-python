//! The part in Rust of the Python SDK. It is private: `python/cokuyo` gives it its
//! types and its documentation.

mod alarms;
mod client;
mod convert;
mod ending;
mod errors;
mod events;
mod follow;
mod logs;
mod runtime;

use pyo3::prelude::*;

#[pymodule]
mod _native {
    use pyo3::prelude::*;

    #[pymodule_export]
    use crate::alarms::NativeFollowingAlarms;
    #[pymodule_export]
    use crate::client::{NativeClient, connect, connect_driver};
    #[pymodule_export]
    use crate::follow::{
        NativeCommand, NativeCommands, NativeEventPages, NativeFollowing, NativeFollowingEvery,
        NativeHistoryFile, NativeHistoryValues,
    };

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let end = wrap_pyfunction!(crate::ending::end, module)?;
        let atexit = module.py().import("atexit")?;
        atexit.call_method1("register", (end,))?;
        module.add("__version__", env!("CARGO_PKG_VERSION"))
    }
}
