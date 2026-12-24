"""Counts the changes of a variable.

It goes on where it was when it starts again, because it keeps the last batch next
to the count.
"""

import json
import os
import sys
from pathlib import Path

import cokuyo

FILE = Path("count.json")


def main() -> None:
    """Count the changes of the variable of the command line until Ctrl+C."""
    count, last_seq = json.loads(FILE.read_text()) if FILE.exists() else (0, None)
    with cokuyo.connect(
        os.environ["COKUYO_ADDRESS"],
        token=os.environ["COKUYO_TOKEN"],
        key=os.environ.get("COKUYO_KEY"),
    ) as plant:
        following = plant.follow_every(sys.argv[1], after=last_seq)
        for news in following:
            if isinstance(news, cokuyo.Batch):
                count += len(news.changes)
            elif isinstance(news, cokuyo.Gap):
                print(f"some may be missing to {news.through_seq}")
            # Both together, so that a power cut never leaves one without the other.
            kept = FILE.with_suffix(".next")
            kept.write_text(json.dumps([count, following.last_seq]))
            kept.replace(FILE)
            print(count)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
