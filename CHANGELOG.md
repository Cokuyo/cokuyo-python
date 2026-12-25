# Changelog

## 0.5.0

On the Rust SDK 0.6.0:

- `follow_alarms`: the alarms of a folder that need attention, kept up to date.
- `acknowledge`, `shelve`, `unshelve`, `take_out_of_service` and `put_back_in_service`.

## 0.4.0

On the Rust SDK 0.5.0:

- What happened in the plant, with the audit trail: `events`, `event_pages`, and
  `download_events` as a CSV or Parquet file.
- `verify_events` checks that nobody changed a journal of events.

## 0.3.0

On the Rust SDK 0.4.0:

- `connect_driver` and `Driver`, for the program of an External driver: it publishes values
  and qualities, also old ones, and takes to its device what others write.

## 0.2.0

On the Rust SDK 0.3.0:

- What variables had in the past: `history` for a chart or by intervals, `history_values`
  value by value, and `download_history` as a CSV or Parquet file.

## 0.1.0

The first version, on the Rust SDK 0.2.0:

- Logging in with a service account, or as a person.
- Following the last value or every change of variables.
- Reading and writing.
