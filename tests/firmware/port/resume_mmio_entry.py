"""Instrument the unchanged continuation controller inside its original bwrap namespace."""
from pathlib import Path

from resume_wire import require
from steady_mmio import observed
import resume_entry


def execute(engine, image, config, driver, factory):
    mode = config["mmio"]
    require(config["mode"] == "hal" and mode in ("audit", "pages") and
            Path("/fixtures/mmio.txt").read_bytes() == (mode+"\n").encode("ascii"), "wrong frozen MMIO mode")
    buses = []

    def create(lib, layout, locals_):
        require(not buses, "expected a single set of four processors")
        with observed(mode):
            peer = factory(lib, layout, locals_)
        buses.extend(m.m for m in peer.mcus)
        return peer

    result = resume_entry.execute(engine, image, config, driver, create)
    # The C cluster is closed. Evidence reads only the four CPU models'
    # synthetic pages and counters, without issuing any peer transactions.
    require(len(buses) == 4 and len({id(m.cpu) for m in buses}) == 4 and
            all(m.use_pages == (mode == "pages") for m in buses), "wrong peripheral adapters")
    result["mmio"] = dict(mode=mode, nodes=[m.evidence() for m in buses])
    return result
