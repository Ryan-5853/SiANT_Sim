"""Check the full H723ZE DMAMUX request and every UART/OSPI pad on rebuilt lab images."""
import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_routes as frozen
import h723
import st_check
from st_data import data_candidates
from config import Invalid, encode, parse_json, publish
from ioc import read_file

ROOT = frozen.ROOT
PROFILE = dict(kind="siant-h723-route-assignments", schema_version=1, hardware_verified=False,
               deployable=False, flashed=False, external_access=False, physical_protocol=None,
               mmio="synthetic", host_release_allowed=False)
UART = dict(PD8="USART3_TX", PD9="USART3_RX")
OSPI = {p: "OCTOSPIM_P1_"+s for p, s in zip(
    ("PD11", "PD12", "PE2", "PD13", "PE7", "PE8", "PE9", "PE10", "PF10", "PG6"),
    ("IO0", "IO1", "IO2", "IO3", "IO4", "IO5", "IO6", "IO7", "CLK", "NCS"), strict=True)}


def require(test, field):
    if not test:
        raise ValueError(field)


def catalog(st):
    """Include blocked and analog-switch candidates without enabling any of them."""
    mcu, gpio, _ = st_check.read_db(st)
    resources = h723.check(ROOT/"configs/targets/node0.json")["resources"]
    pins = st_check.pins(mcu, gpio, resources)
    serial = {(re.split(r"[-(]", p.get("Name"))[0], int(p.get("Position")), item.get("Name"))
              for p in mcu.findall("{*}Pin") for item in p.findall("{*}Signal")
              if item.get("Name") in UART.values()}
    expected = {(pin, row["package_pin"], row["signal"])
                for pin, row in pins.items() if row["signal"] in UART.values()}
    require(len(serial) == 6 and serial == expected, "incomplete UART package data")
    pads = [dict(pin=pin, package_pin=position, signal=signal, af=7) for pin, position, signal in sorted(serial)]
    spec = data_candidates(mcu, gpio, resources)
    for desc in spec["pin_options"]:
        pads.append({k: desc[k] for k in ("pin", "package_pin", "signal", "af")})
    mapped, positions = {}, {}
    for entry in pads:
        pad, pos, af = entry["pin"], entry["package_pin"], entry["af"]
        match = re.fullmatch(r"P([A-G])([0-9]|1[0-5])(_C)?", pad)
        require(match and 1 <= pos <= 144 and positions.setdefault(pos, pad) == pad,
                "unexpected package pin " + pad)
        key = match[1], int(match[2]), af
        require(key not in mapped, "ambiguous AF " + pad)
        mapped[key] = entry
    require(len(mapped) == 67, "pin coverage")
    return mapped


def word(raw, label):
    require(type(raw) is int and 0 <= raw < 1 << 32, "bad register "+label)
    return raw


def check(stage, candidates, rx, kind):
    native = kind.startswith("native")
    expected = UART | OSPI if kind == "ospi" else UART
    pins = stage["gpio"]
    clocks = word(stage["rcc"]["AHB4ENR"], "RCC.AHB4ENR")
    captured = "ABCD" if native else "ABCDEFG"
    require(set(pins) == set(captured), "GPIO coverage")
    # Native snapshots have no E..G registers. The native CPU model has
    # no GPIO page for these ports and the lab must leave them gated.
    if native:
        require(not clocks & 0x70, "native unobserved GPIO clock")
    selected = {}
    for (port, index, af), item in candidates.items():
        if port not in captured:
            continue
        gpio = pins[port]
        mode = (word(gpio["MODER"], port+".MODER") >> (2*index)) & 3
        value = word(gpio["AFRL" if index < 8 else "AFRH"], port+".AFR")
        if mode != 2 or (value >> (4*(index % 8))) & 15 != af:
            continue
        pin, signal = item["pin"], item["signal"]
        require(expected.get(pin) == signal, f"stray {pin} AF{af} {signal}")
        require(clocks & (1 << (ord(port)-65)), "clock off "+pin)
        selected[pin] = signal
    require(selected == expected, "missing pads "+",".join(sorted(expected.keys()-selected.keys())))
    require(set(stage["dma"]) == {str(i) for i in range(16)}, "DMAMUX channels")
    ids = {}
    for i in range(16):
        label = f"DMAMUX1.C{i}"
        value = word(stage["dma"][str(i)]["MUX"], label)
        request = {rx: 45, 1: 46}.get(i, 0)
        # H723 CMSIS DMAMUX_CxCR_DMAREQ_ID is 0xff. This fixed lab also has
        # no other requests, synchronization, events or extra flags.
        require(value & 0xff == request, f"{label} expected {request}, read {value & 0xff}")
        require(value >> 8 == 0, label+" nonzero control")
        if request:
            ids[str(i)] = request
    return dict(requests=ids, assignments=selected, captured_ports=captured)


def mutations(stage, candidates, rx, kind):
    counts = Counter()

    def reject(copy, tag, condition):
        try:
            check(copy, candidates, rx, kind)
        except ValueError as error:
            require(condition in str(error), f"wrong rejection {tag}: {error}")
            counts[tag] += 1
        else:
            raise ValueError("accepted "+tag)

    for index, ch in stage["dma"].items():
        edited = deepcopy(stage)
        active = int(index) in (rx, 1)
        edited["dma"][index]["MUX"] = ch["MUX"] ^ (128 if active else 45)
        reject(edited, "request_bit7" if active else "idle_alias", "DMAMUX1.C"+index)
    for (port, pin, af), candidate in candidates.items():
        if port not in stage["gpio"]:
            continue
        edited = deepcopy(stage)
        gpio = edited["gpio"][port]
        edited["rcc"]["AHB4ENR"] |= 1 << (ord(port)-65)
        field, shift = ("AFRL" if pin < 8 else "AFRH"), 4*(pin % 8)
        present = ((gpio["MODER"] >> (2*pin)) & 3) == 2 and ((gpio[field] >> shift) & 15) == af
        gpio["MODER"] &= ~(3 << (2*pin))
        if not present:
            gpio["MODER"] |= 2 << (2*pin)
            gpio[field] = (gpio[field] & ~(15 << shift)) | (af << shift)
        name = "uart" if candidate["signal"].startswith("USART") else "ospi"
        reject(edited, name+("_missing" if present else "_extra"), candidate["pin"])
    for index in (rx, 1):
        edited = deepcopy(stage)
        edited["dma"][str(index)]["MUX"] |= 1 << 16
        reject(edited, "sync", "nonzero control")
    if kind.startswith("native"):
        for index in (4, 5, 6):
            edited = deepcopy(stage)
            edited["rcc"]["AHB4ENR"] |= 1 << index
            reject(edited, "unobserved_port", "native unobserved")
    return counts


def audit(snapshots, summary, st):
    data = parse_json(snapshots, "routes", "snapshots.json")
    base = parse_json(summary, "routes", "summary.json")
    require(base["ok"] is True and base["snapshots_sha256"] == sha256(snapshots).hexdigest()
            and base["images"] == len(data["images"]) == 12 and base["mmio_stages"] == 36 and
            base["tx_guard_cases"] == 40 and data["archive"]["rebuilt"] == 8, "incomplete lab")
    require(all(source[k] is False for source in (base, data)
                for k in ("hardware_verified", "deployable", "external_access")), "wrong scope")
    candidates = catalog(st)
    rows, counts = [], Counter()
    for image in data["images"]:
        for name, stage in image["states"].items():
            try:
                found = check(stage, candidates, image["rx"], image["kind"])
                cases = mutations(stage, candidates, image["rx"], image["kind"])
            except ValueError as exc:
                raise ValueError(f"{image['name']} {name}: {exc}") from exc
            counts.update(cases)
            rows.append(dict(image=image["name"], stage=name, rejected=cases, **found))
    require(len(rows) == 36 and counts["request_bit7"] == 72 and counts["ospi_missing"] == 20
            and counts["uart_missing"] == 72 and counts["uart_extra"] == 144, "probe coverage")
    inputs = [HERE/"test_routes_exact.py", Path(st_check.__file__), ROOT/"tools/firmware/st_data.py"]
    return dict(PROFILE, observations=rows, rejected=counts, pins=list(candidates.values()),
                original=base, database=st_check.DB, ok=True, request_mask=255,
                readers={p.name: frozen.digest(p) for p in inputs})


def run(args):
    # Historical snapshots are optional byte-for-byte references. Never
    # interpret an existing archive as a new successful CPU run.
    if args.output:
        path = args.output.resolve()
        require(not path.exists() and not args.output.is_symlink(), "use a new output directory")
        for directory in (args.st_root, args.suite, args.reference):
            if directory:
                require(not path.is_relative_to(directory.resolve(strict=True)), "read-only input directory")
    with TemporaryDirectory(prefix="routes-exact-") as folder:
        result = Path(folder)/"fresh"
        subprocess.run([sys.executable, "-E", "-B", "-s", "-S", HERE/"test_routes.py", "--wheel", args.wheel,
                        "--st-root", args.st_root, "--suite", args.suite, "--output", result],
                       stdout=subprocess.DEVNULL, check=True, timeout=420)
        files = {name: read_file(result/name, 2 << 20) for name in ("snapshots.json", "summary.json")}
    if args.reference:
        for name, payload in files.items():
            require(read_file(args.reference/name, 2 << 20) == payload, "historical mismatch "+name)
    checked = audit(files["snapshots.json"], files["summary.json"], args.st_root)
    files["exact.json"] = encode(checked).encode()
    if args.output:
        with publish(args.output) as directory:
            for name, data in files.items():
                (directory/name).write_bytes(data)
    print(encode(dict(PROFILE, ok=True, reference_checked=bool(args.reference),
                      snapshots_sha256=checked["original"]["snapshots_sha256"],
                      exact_sha256=sha256(files["exact.json"]).hexdigest(), candidates=len(checked["pins"]),
                      stages=len(checked["observations"]), rejected=checked["rejected"])), end="")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for arg in ("st-root", "wheel", "suite"):
        parser.add_argument("--"+arg, required=True, type=Path)
    parser.add_argument("--output", type=Path, help="new audit directory")
    parser.add_argument("--reference", type=Path, help="require both original route reports to match")
    try:
        run(parser.parse_args())
    except (Invalid, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit("route audit: "+str(error))
