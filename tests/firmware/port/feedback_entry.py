"""Single-purpose bwrap entry. Controller, engine and both firmware components are staged read-only."""
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

sys.path[:0] = ["/", "/fixtures"]
from boot_model import check_double
from model import Model
from arm_cluster import ArmCluster
from fw_replay import load_driver
import firmware_feedback

BASE = Path("/fixtures")


def factory(driver, layout, locals_):
    return ArmCluster(driver, layout, locals_, Model)


def main():
    check_double()
    config = json.loads((BASE/"config.json").read_bytes())
    engine = BASE/"siant-feedback-engine"
    image = BASE/"weights.bin" if config["model"] == "smollm2" else None
    driver = load_driver(BASE/"peer.so")
    with redirect_stdout(sys.stderr):
        result = firmware_feedback.execute(engine, image, config, driver, factory)
    if type(result) is not dict:
        raise ValueError("expected one controller result")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
