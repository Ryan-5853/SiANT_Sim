#!/usr/bin/env python3
"""Compare four generated Linux pinouts with the H723ZE top view. No physical access."""
import argparse
from collections import Counter
import csv
import io
import json
from pathlib import Path
import sys

from board_suite import load, sha, require

# Independently transcribed pin locations from DS13313 Rev 5, Fig. 6 and pin table.
# Left, bottom, right, top, in counter-clockwise order starting at the pin 1 mark.
SOURCE = "https://www.st.com/resource/en/datasheet/dm00701028.pdf#page=55"
LOCATIONS = """
PE2 PE3 PE4 PE5 PE6 VBAT PC13 PC14-OSC32_IN PC15-OSC32_OUT PF0 PF1 PF2
PF3 PF4 PF5 VSS VDD PF6 PF7 PF8 PF9 PF10 PH0-OSC_IN PH1-OSC_OUT
NRST PC0 PC1 PC2_C PC3_C VDD VSSA VREF+ VDDA PA0 PA1 PA2
PA3 VSS VDD PA4 PA5 PA6 PA7 PC4 PC5 PB0 PB1 PB2
PF11 PF12 VSS VDD PF13 PF14 PF15 PG0 PG1 PE7 PE8 PE9
VSS VDD PE10 PE11 PE12 PE13 PE14 PE15 PB10 PB11 VCAP VDD
PB12 PB13 PB14 PB15 PD8 PD9 PD10 PD11 PD12 PD13 VSS VDD
PD14 PD15 PG2 PG3 PG4 PG5 PG6 PG7 PG8 VSS VDD33USB PC6
PC7 PC8 PC9 PA8 PA9 PA10 PA11 PA12 PA13 VCAP VSS VDD
PA14 PA15 PC10 PC11 PC12 PD0 PD1 PD2 PD3 PD4 PD5 VSS
VDD PD6 PD7 PG9 PG10 PG11 PG12 PG13 PG14 VSS VDD PG15
PB3 PB4 PB5 PB6 PB7 BOOT0 PB8 PB9 PE0 PE1 PDR_ON VDD
""".split()
ALIASES = {105: "(JTMS/SWDIO)", 109: "(JTCK/SWCLK)", 110: "(JTDI)", 133: "(JTDO/TRACESWO)", 134: "(NJTRST)"}
SPECIAL = {"NRST": "Reset", "BOOT0": "Boot", "VREF+": "MonoIO"}
COMMON = {23: "RCC_OSC_IN", 24: "RCC_OSC_OUT", 77: "USART3_TX", 78: "USART3_RX",
          105: "DEBUG_JTMS-SWDIO", 109: "DEBUG_JTCK-SWCLK"}
PORT = {80: ("IO0", 9), 81: ("IO1", 9), 1: ("IO2", 9), 82: ("IO3", 9),
        58: ("IO4", 10), 59: ("IO5", 10), 60: ("IO6", 10), 63: ("IO7", 10),
        22: ("CLK", 9), 91: ("NCS", 10)}
OCTAL = {n: "OCTOSPIM_P1_"+s for n, (s, _) in PORT.items()}
PART = "STM32H723ZET6"
FOLDERS = {"boards/hal-tick": "board-report.json", "ospi/ospi": "ospi-resources.json"}
COLUMNS = ["Position", "Name", "Type", "Signal", "Label"]


def pin_type(name):
    if name in SPECIAL:
        return SPECIAL[name]
    return "Power" if name.startswith("V") or name == "PDR_ON" else "I/O"


def table(raw, octal):
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True))
    require(len(rows) == 145 and rows[0] == COLUMNS, "expected exactly 144 package pins and one header")
    signals = COMMON | OCTAL if octal else COMMON
    result = []
    for pos, (name, row) in enumerate(zip(LOCATIONS, rows[1:], strict=True), 1):
        kind = pin_type(name)
        signal = signals.get(pos, "")
        require(row == [str(pos), name+ALIASES.get(pos, ""), kind, signal, ""],
                f"unexpected pinout line for pin {pos} ({name})")
        result.append(dict(position=pos, pin=name, cube_name=row[1], type=kind, signal=signal))
    return result


def claims(record):
    require(all(record[k] is False for k in ("hardware_verified", "deployable", "flashed")),
            "expected a non-deployable offline lab")


def check_report(record, octal, rx):
    claims(record)
    require(record["part" if octal else "chip"] == PART and record["package"] == "LQFP144"
            and record["uart_rx_stream" if octal else "rx_stream"] == rx, "wrong part, package or RX stream")
    if not octal:
        p = record["settings"]
        require(record["generator_verified"] is True and p["tx_pin"] == "PD8" and p["rx_pin"] == "PD9"
                and p["rx_stream"] == rx and p["tx_stream"] == 1 and p["baud"] == 3000000, "wrong command route")
        return
    require(record["uart_tx_stream"] == 1 and record["controller"] == "OCTOSPI1"
            and record["manager_port"] == 1 and record["dqs"] is False, "wrong OSPI route")
    expected = {}
    for pos, (_, af) in PORT.items():
        name = LOCATIONS[pos-1]
        expected[name] = dict(pin=name, package_pin=pos, port="P1", signal=OCTAL[pos], af=af,
                              macro=f"GPIO_AF{af}_OCTOSPIM_P1", blocked_by=None)
    require(record["pins"] == expected, "unexpected OCTOSPIM pin or AF")


def decode(raw):
    def unique(fields):
        require(len(dict(fields)) == len(fields), "duplicate field in lab report")
        return dict(fields)
    return json.loads(raw, object_pairs_hook=unique)


def review(folder):
    """After board_suite verify, bind the pin tables to the very same acceptance file."""
    lab = load(folder, "acceptance.json")
    manifest = decode(lab)
    claims(manifest)
    require(manifest["kind"] == "siant-h723-linux-lab" and manifest["part"] == PART and
            manifest["mmio"] == "synthetic", "wrong lab profile")
    inputs, variants = {}, {}
    for group, filename in FOLDERS.items():
        octal = group == "ospi/ospi"
        for rx in (0, 2):
            key = f"{group}-rx{rx}"
            project = manifest["projects"][key]
            data = load(folder, key+"/"+filename)
            require(sha(data) == project["report_sha256"] and project["rx_stream"] == rx,
                    "wrong project record "+key)
            report = decode(data)
            check_report(report, octal, rx)
            raw = load(folder, key+"/pinout.csv", 65536)
            require(sha(raw) == report["pinout_sha256"], "unbound pin table "+key)
            inputs[key] = dict(report_sha256=sha(data), pinout_sha256=sha(raw))
            rows = table(raw, octal)
            if rx == 0:
                variants[group] = rows
            else:
                require(rows == variants[group], "pin assignment changed with DMA stream")
    pins = []
    for basic, bus in zip(*variants.values(), strict=True):
        n = basic["position"]
        af = PORT[n][1] if n in PORT else 7 if n in (77, 78) else None
        pins.append(dict(**basic, ospi_signal=bus["signal"], af=af))
    return dict(schema_version=1, part=PART, package="LQFP144", view="top", datasheet=SOURCE,
                datasheet_revision="DS13313 Rev 5", acceptance_sha256=sha(lab), inputs=inputs,
                types=dict(Counter(p["type"] for p in pins)), pins=pins,
                hardware_verified=False, deployable=False, flashed=False)


def export(result, target):
    target.mkdir(parents=True)
    with (target/"pin-review.json").open("x", encoding="utf-8") as fp:
        json.dump(result, fp, indent=2, allow_nan=False)
        fp.write("\n")
    with (target/"pin-review.csv").open("x", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=list(result["pins"][0]))
        writer.writeheader()
        writer.writerows(result["pins"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--suite", type=Path, required=True, help="existing verified Linux H723ZE suite")
    parser.add_argument("--output", type=Path, help="new directory for CSV and JSON")
    args = parser.parse_args()
    try:
        result = review(args.suite)
        if args.output:
            export(result, args.output)
        print(json.dumps(dict(acceptance_sha256=result["acceptance_sha256"], types=result["types"],
                              pinouts=len(result["inputs"]), positions=len(result["pins"]),
                              hardware_verified=False)))
    except (OSError, ValueError, TypeError, KeyError, csv.Error, RecursionError) as exc:
        sys.exit(f"pin review: {exc}")
