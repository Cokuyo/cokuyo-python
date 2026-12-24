"""Writes a number to a variable."""

import os
import sys

import cokuyo


def main() -> None:
    """Write what the command line says."""
    _, variable, number = sys.argv
    with cokuyo.connect(
        os.environ["COKUYO_ADDRESS"],
        token=os.environ["COKUYO_TOKEN"],
        key=os.environ.get("COKUYO_KEY"),
    ) as plant:
        try:
            stored = plant.write(variable, float(number))
        except cokuyo.WriteUnknownError:
            print("look at the machine: it may be done or not")
        else:
            print(f"stored in the batch {stored.seq}")


if __name__ == "__main__":
    main()
