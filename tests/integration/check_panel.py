"""Carry a web configuration through an offline ARM build and a timed MCU command."""

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from check_board import require
from check_lab import ROOT, expected_time, load, run


def verify(node, simulator, work):
    settings = dict(rx_stream=7, tx_stream=4, rx_pin="PC11", tx_pin="PB10",
                    uart_source="PCLK1", baud=115200, timeout_ms=50)
    response = subprocess.run(
        [node, Path(__file__).with_name("panel_export.mjs")], cwd=work,
        input=json.dumps(settings), stdout=subprocess.PIPE, text=True, check=True, timeout=20)
    panel = json.loads(response.stdout)
    require(panel["ok"], True, "panel")
    files = {"board": "boards/h723-lab.json", "firmware": "firmware/command.json",
             "target": "targets/node0.json"}
    # All paths are chosen locally. Preserve the registered example unchanged.
    for section, name in files.items():
        path = work / name
        path.parent.mkdir()
        path.write_text(json.dumps(panel["resolved"][section]), encoding="utf-8")
    proc = subprocess.run(
        [ROOT / "tools/firmware/siant-fw", "build", "--target", files["target"],
         "--output", "built"], cwd=work, stdout=subprocess.PIPE, text=True, check=True, timeout=60)
    built = json.loads(proc.stdout)
    require(built["build"]["build_id"], panel["input_sha256"], "image input ID")
    for key in ("resources", "hardware"):
        require(built[key], panel[key], key)
    require(built["capabilities"]["deployable"], False, "deployable")
    require(built["capabilities"]["hardware_verified"], False, "hardware_verified")
    uart = built["resources"]["uart"]
    rate = (uart["kernel_hz"] + uart["brr"] // 2) // uart["brr"]
    require(built["hardware"]["command"]["baud"], rate, "rounded UART rate")
    lab = load(ROOT / "configs/hardware/lab-1.json")
    synthetic = dict(lab, **built["hardware"])
    source = work / "panel-hardware.json"
    source.write_text(json.dumps(synthetic), encoding="utf-8")
    experiment = load(ROOT / "configs/experiments/p1-fill.json")
    experiment.update(hardware=source.name)
    config = work / "panel-p1.json"
    config.write_text(json.dumps(experiment), encoding="utf-8")
    result = run(simulator, config, work / "simulated")
    require(result["status"], "OK", "FILL")
    require(result["output_hex"], "a5" * 32, "simulated AXI")
    require(result["sim_time_ns"], expected_time(synthetic), "adjusted UART time")
    if result["sim_time_ns"] == expected_time(lab):
        raise AssertionError("expected a distinct duration at the new baud rate")
    print(f"Web panel -> ARM -> P1: {rate} baud, {result['sim_time_ns']} ns, no hardware")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("simulator", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="siant panel ") as temp:
        verify(args.node.resolve(), args.simulator.resolve(), Path(temp))
