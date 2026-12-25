"""Shows the alarms of a folder that need attention, each time they change."""

import os
import sys

import cokuyo


def main() -> None:
    """Follow the alarms of the folder of the command line until Ctrl+C."""
    with cokuyo.connect(
        os.environ["COKUYO_ADDRESS"],
        token=os.environ["COKUYO_TOKEN"],
        key=os.environ.get("COKUYO_KEY"),
    ) as plant:
        alarms = plant.follow_alarms(*sys.argv[1:2])
        for news in alarms:
            for alarm in news.changed:
                print(f"{alarm.priority}: {alarm.message}")
            for alarm in news.gone:
                print(f"over: {alarm.message}")
            note = "" if news.is_current else " (no connection)"
            print(f"{len(alarms.list)} need attention{note}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
