"""Generate installed defaults while preserving source acquisition settings."""

import sys
from pathlib import Path

import yaml


def main():
    config = yaml.safe_load(Path(sys.argv[1]).read_text())
    installation = config["_installation"]
    if sys.argv[3] != "default":
        installation["backend"] = sys.argv[3]
    if installation["backend"] not in ("usb", "pci"):
        raise ValueError("SpinCore backend must be usb or pci")
    if (
        type(installation["board_index"]) is not int
        or installation["board_index"] < 0
    ):
        raise ValueError("SpinCore board_index must be a nonnegative integer")
    Path(sys.argv[2]).write_text(yaml.safe_dump(config, sort_keys=False))
    print(installation["backend"])
    print(installation["board_index"])


if __name__ == "__main__":
    main()
