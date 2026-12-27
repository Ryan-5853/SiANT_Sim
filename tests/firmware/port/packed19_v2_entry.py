"""Trusted V2 engine profile and its isolated, single-position CPU entry."""
from contextlib import redirect_stdout
from hashlib import sha256
import json
import sys

REVISION = "046e563688709e1e85d61aa695a2efa277b1cde6"
HASHES = {"f809f176aaae48abba6d8f690b05f2bbfdeac5bd7203060c7303b65250ab3b7f": "unix_makefiles",
          "3df31202992d9ca04ed8d37edd0dd1343038d411645226b4c7860c0197f75055": "ninja"}
IMAGE = "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c"


def profile(engine):
    if engine not in HASHES:
        raise ValueError("expected the checked V2 engine")
    return dict(model="smollm2", precision="w4a8", schedule="paired", mode="packed_first_v2",
                plan_revision=REVISION, image_sha256=IMAGE, engine_sha256=engine)


def main():
    # The previous profile's main() is not an admission path for this ELF.
    # Reuse its execution helpers only after checking the two new inputs.
    sys.path[:0] = ["/", "/fixtures"]
    import packed19_entry as cpu
    cfg = cpu.fw.decode((cpu.BASE/"config.json").read_bytes())
    cpu.require(cfg == profile(sha256(cpu.ENGINE.read_bytes()).hexdigest()), "bad V2 profile")
    image = sha256()
    with cpu.IMAGE.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            image.update(block)
    cpu.require(image.hexdigest() == IMAGE, "wrong V2 image")
    boot = cpu.boot
    boot.check_guard()
    boot.live.check_double()
    boot.live.Console, boot.live.Processor = boot.Linked, boot.xe.Measured
    driver = cpu.fw.load_driver(cpu.BASE/"peer.so")
    with redirect_stdout(sys.stderr):
        host, baseline = cpu.run(driver, cpu.fw.Cluster)
        arm, actual = cpu.run(driver, cpu.Observed)
        cpu.require(actual == baseline and arm["common"] == host["common"], "V2 C or M7 discrepancy")
        try:
            cpu.run(driver, cpu.ShortLast)
        except cpu.ShortRead as blocked:
            fault = blocked.args[0]
        else:
            raise ValueError("missing short transfer rejection")
    print(json.dumps(dict(arm=arm, c=host, fault=fault, raw=actual.hex()), allow_nan=False))


if __name__ == "__main__":
    main()
