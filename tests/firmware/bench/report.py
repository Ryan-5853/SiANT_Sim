"""Emit offline schema/algorithm fixtures for P7. The clock is synthetic."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import platform
import statistics
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools/firmware"))
from bench_data import export
from config import Invalid

COUNT = 407
SCOPES = {"empty": 1, "dispatch": 181, "kernel": 180, "dsp": 9, "traffic": 36}
BOUNDARIES = {
    "empty": "measurement markers plus indirect no-op call",
    "dispatch": "validated full datagram through response construction, including kernel, excluding UART",
    "kernel": "fw_kernel only, with validated prepared local inputs",
    "dsp": "checked Q8 dot prototype plus result store, no frame",
    "traffic": "local read and sum, memset or memcpy, no frame",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def stats(raw):
    require(len(raw) == 100, "expected 100 samples")
    for j, s in enumerate(raw):
        require(all(type(v) is int and 0 <= v < 1 << 32 for v in s.values()), "invalid counter")
        require(s["guard_us"] == 1 and (s["stop"] - s["start"]) % (1 << 32) == s["cycles"] ==
                97 + j % 11, "invalid synthetic bracket")
        require(not j or s["start"] == raw[j - 1]["stop"], "discontinuous counter")
    values = sorted(s["cycles"] for s in raw)
    wraps = sum(s["stop"] < s["start"] for s in raw)
    require(wraps == 1, "expected exactly one counter rollover in the series")
    return dict(min=values[0], max=values[-1], median=statistics.median(values), p95=values[94],
                wraps=wraps, count=len(values))


def inspect(cases):
    require(len(cases) == COUNT and Counter(c["scope"] for c in cases) == SCOPES, "wrong case set")
    scalar, dispatch, dsp = {}, {}, {}
    signatures, memory = {}, set()
    for j, c in enumerate(cases):
        require(c["index"] == j and c["warmups"] == 10 and len(c["args"]) == 7, "bad sample header")
        c.update(stats(c["samples"]), source="synthetic_counter", fit_eligible=False, hardware_verified=False)
        op, fmt, scope = c["op"], c["fmt"], c["scope"]
        a, d, n = c["axi_bytes"], c["dtcm_bytes"], c["arithmetic_base_cycles"]
        c["placement"] = "mixed" if a and d else "axi" if a else "dtcm" if d else "none"
        if scope == "traffic":
            require(not op and not fmt and not n and bool(a) != bool(d), "bad traffic specimen")
            c["payload_bytes"] = (a + d) // (2 if c["access"] == "copy" else 1)
            memory.add((c["placement"], c["access"], c["payload_bytes"]))
        elif op:
            require(32 <= op <= 46 and 1 <= fmt <= 4 and n > 0 and a + d > 0, "bad kernel specimen")
            key = (op, fmt, c["flags"], *c["args"])
            group = {"dispatch": dispatch, "kernel": scalar, "dsp": dsp}[scope]
            require(key not in group, "duplicate kernel case")
            group[key] = (c["signature"], n, a, d)
            placement_independent = (op, fmt, c["flags"],
                                     *(arg & 0xffffff if arg >> 24 in (1, 2) else arg for arg in c["args"]))
            entry = (c["signature"], n, a + d)
            require(signatures.setdefault(placement_independent, entry) == entry, "pool-dependent result")
        else:
            require(scope in ("dispatch", "empty") and not (a or d or n), "bad overhead specimen")
    require(memory == {(m, kind, size) for m in ("axi", "dtcm") for kind in ("read", "write", "copy")
                       for size in (32, 128, 512, 1024, 4096, 8192)}, "missing traffic case")
    require(len(signatures) == 60 and scalar == dispatch and all(v == scalar[k] for k, v in dsp.items()),
            "paired reference differs")
    require({k[0] for k in scalar} == set(range(32, 47)), "missing opcode")

def nops(driver):
    raw = subprocess.check_output([driver, "--nops"], timeout=60)
    header, *cases = map(json.loads, raw.splitlines())
    require(header["source"] == "synthetic_counter" and header["hardware_verified"] is False
            and header["fit_eligible"] is False and header["cases"] == len(cases) == 5,
            "unexpected dispatch series")
    for index, case in enumerate(cases):
        n = 1 << index
        require(case["index"] == index and case["scope"] == "dispatch" and case["access"] == "regular"
                and case["records"] == n and case["request_bytes"] == 20 + 32 * n and case["warmups"] == 10,
                "wrong NOP batch")
        require(case["args"] == [0] * 7 and not any(case[k] for k in
                ("op", "fmt", "flags", "signature", "arithmetic_base_cycles", "axi_bytes", "dtcm_bytes")),
                "unexpected NOP feature")
        case.update(stats(case["samples"]), source="synthetic_counter", fit_eligible=False, hardware_verified=False)
    return dict(raw_sha256=hashlib.sha256(raw).hexdigest(), records=[c["records"] for c in cases],
                source="synthetic_counter", fit_eligible=False, hardware_verified=False, cases=cases)


def collect(driver):
    raw = subprocess.check_output([driver], timeout=60)
    header, *cases = map(json.loads, raw.splitlines())
    require(header["source"] == "synthetic_counter" and header["hardware_verified"] is False and
            header["fit_eligible"] is False and header["cases"] == COUNT, "unexpected clock or source")
    inspect(cases)
    return dict(schema_version="0.1", isa_version="0.1", source="synthetic_counter",
                hardware_verified=False, fit_eligible=False, board_id=None, silicon_revision=None,
                cpu_hz=None, irq_policy="uncontrolled_host", cache_state="prepared_not_measured",
                clock=dict(cycle_bits=32, unit="synthetic_ticks", guard_unit="synthetic_us",
                           guard_limit_us=20000, guard_upper_hz=520000000, overhead_case=0,
                           median="mean_of_middle_two", p95="nearest_rank", subtracted=False),
                build=dict(arch=platform.machine(), compiler=header["compiler"], link_region="host",
                           fp_contract="off", fast_math=False, dsp_enabled=header["dsp_enabled"],
                           driver_sha256=hashlib.sha256(driver.read_bytes()).hexdigest()),
                scopes=BOUNDARIES, counts=SCOPES, raw_sha256=hashlib.sha256(raw).hexdigest(), cases=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path, help="Trusted build of siant-fw-bench")
    parser.add_argument("--summary", action="store_true", help="Omit individual cases")
    parser.add_argument("--include-nops", action="store_true", help="Add the independent 1/2/4/8/16 NOP series")
    parser.add_argument("--export", type=Path, help="Publish raw synthetic CSV, feature plan, report and hashes")
    args = parser.parse_args()
    try:
        report = collect(args.driver.resolve())
        if args.include_nops or args.export:
            report["nop_sweep"] = nops(args.driver.resolve())
        if args.export:
            report["export"] = export(report, args.export)
    except (Invalid, OSError, ValueError, KeyError, subprocess.SubprocessError) as err:
        sys.exit(str(err))
    if args.summary:
        if "nop_sweep" in report:
            del report["nop_sweep"]["cases"]
        del report["cases"]
    print(json.dumps(report, separators=(",", ":"), sort_keys=True))


if __name__ == "__main__":
    main()
