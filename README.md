# cokuyo

The Python SDK of [Cokuyo](https://github.com/Cokuyo), a SCADA platform. It follows,
reads and writes the variables of a plant, and gives their history. It also connects a
machine or a system of your own as a driver.

```sh
pip install cokuyo
```

```python
import cokuyo

with cokuyo.connect("https://planta-norte", token=token) as plant:
    plant.write("/north/pump1/start", True)
    print(plant.read("/north/line1/temperature").value)

    for news in plant.follow(["/north/line1/temperature"]):
        match news:
            case cokuyo.Update(name, _, value, is_current):
                print(name, value, "up to date:", is_current)
            case cokuyo.Lost(name, error):
                print(name, "is no longer followed:", error)
```

It is the [Rust SDK](https://github.com/Cokuyo/cokuyo-rust) with a Python face, so both
do the same when the network fails. The administration of a plant (its tree, users and
roles) is not in it yet. Until version 1.0, anything may change.

It needs Python 3.10 or later. There are packages for Linux (x86-64 and ARM64, such as a
Raspberry Pi with a system of 64 bits), Windows (x86-64) and macOS. Elsewhere, `pip`
compiles it, which needs [Rust](https://rustup.rs) and a C compiler.

## A driver of your own

A program that reads a machine or a system by itself registers as an **External driver** in
Cokuyo, which gives it a token. It uses only the variables in the table of that driver.

```python
with cokuyo.connect_driver("https://planta-norte", token=token) as oven:
    oven.publish("/north/oven/temperature", 21.5)

    # What people and other programs write, to take it to the device.
    for news in oven.commands("/north/oven/target"):
        if isinstance(news, cokuyo.Command):
            try:
                heat_to(news.value.data)
            except OvenError as error:
                news.failed(error)
            else:
                news.applied()
```

- While the program is away, its variables are marked as not trusted, and whoever writes one
  that it takes to the device is told at once.
- `publish_all` gives up to 10,000 values at once, which is the fast way.
- `set_quality` marks some variables when the device does not answer.
- `publish(..., late=True)` gives old values, which only go to the history.
- A driver has one program at a time. When another one connects with the same token, this
  one gets a `ReplacedError` and does not try again.

## When the connection is lost

The SDK connects again by itself, first after about a second and then less often, up to
every 30 seconds.

- **What is followed** goes on. Meanwhile each value is marked as not current. `follow`
  then gives what each variable has now, and `follow_every` gives the changes that were
  missed, in order and only once.
- **The alarms** go on too, and only what is different after the cut is told.
- **A write without an answer** is sent again for 10 seconds, or for as long as the
  program says, up to 10 minutes. The server knows it by its number, so it is never done
  twice. After that it is a `WriteUnknownError`: it may be done or not.
- **A write that the server refused** is never sent again by itself. After an order of 50
  and another of 60, a late 50 would win.
- **What a driver publishes** is sent again for 10 seconds or for as long as the program
  says. It is stored in order and never twice. Then the driver gives back the quality that
  its variables had, and takes its commands again.

To go on after a restart of the program, keep `last_seq` with your own data and give it to
`follow_every(..., after=last_seq)`. The SDK keeps nothing on disk.

What happens with the connection goes to the logger `cokuyo` of
[`logging`](https://docs.python.org/3/library/logging.html).

## The alarms

```python
alarms = plant.follow_alarms("/north", min_priority="high")
for news in alarms:
    print(
        len(alarms.list), "need attention", "" if news.is_current else "(no connection)"
    )
    for alarm in news.changed:
        print(alarm.priority, alarm.message)
```

The first news have the whole list, and the next ones what changes. `list` has all of them,
the most urgent first. Those that are shelved or out of service come only with
`with_hidden=True`.

```python
plant.acknowledge(alarm, comment="On my way")
plant.shelve(alarm, timedelta(hours=1), "Cleaning the sensor")
```

An acknowledgement is of what the person saw: if the alarm became active again after that,
it is refused with `"CONFLICT"`. An `AlarmsError` says which alarms were refused and why;
the others are done. `unshelve`, `take_out_of_service` and `put_back_in_service` do the
rest.

## The history

```python
# What each hour was like, since the first of December at the plant.
past = plant.history("/north/pump1/speed", "2026-12-01", every="1h")
for hour in past.series[0].intervals:
    print(hour.start, hour.average, hour.max)

# Every value as a file, which pandas reads with `read_parquet`.
file = plant.download_history("/north/pump1/speed", "2026-12-01", format="parquet")
file.save("december.parquet")
```

Without `every`, `history` gives what a chart needs: each value of the variables that have
few, and intervals of the others. `history_values` gives each one, in pages. When a
download is cut, it ends with an error, so a part of the file is never taken for the whole.

## What happened

```python
for event in plant.events(kinds=["write"], path="/north", start="2026-12-01"):
    print(event.time, event.author.name, event.path, event.before, "->", event.after)

verified = plant.verify_events("audit")
print(verified.problem or "nobody changed it", verified.last)
```

The newest come first, 100 unless `limit` says another number. `event_pages` gives all of
them and `download_events` a file. The account gets only what it may read: writes, changes
of the configuration and logins need the permission `Audit`.

`verify_events` checks that nobody changed or took out an entry. Keep `last` somewhere
outside the server and give it back as `since` the next time: then not even whoever can
write on its disk can make up another trail.

## Whom to trust

The SDK trusts the certificates that the operating system trusts. A server at a plant often
has its own:

```python
# The authority of the plant.
cokuyo.connect("planta-norte", token=token, authorities=Path("plant.crt").read_text())
# Or the key of the server, whose fingerprint `cokuyo-server init` shows.
cokuyo.connect("planta-norte", token=token, key="3A:5F:...")
```

## Threads, asyncio and processes

A call waits until it is done, and lets the other threads work meanwhile. A client may be
used from several threads.

- To do something else between the news, `line.next(timeout=1)` gives `None` when there
  were none in that time. Nothing is lost.
- `line.close()`, from any thread, ends the `for` that waits for its news.
- In asyncio, call it in a thread: `await asyncio.to_thread(plant.read, "/north/speed")`.
- A process made with `fork` has to connect again.

## Examples

They read the address, the token and the fingerprint of the key from `COKUYO_ADDRESS`,
`COKUYO_TOKEN` and, if it is needed, `COKUYO_KEY`.

```sh
python examples/watch.py /north/line1/temperature
python examples/write.py /north/pump1/speed 1200
python examples/count.py /north/line1/boxes
python examples/alarms.py /north
```

`driver.py` is a simulated oven, whose token is that of an External driver with
`/north/oven/*` in its table:

```sh
python examples/driver.py /north/oven
```

## License

MIT; see [LICENSE](https://github.com/Cokuyo/cokuyo-python/blob/main/LICENSE).
