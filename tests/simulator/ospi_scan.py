"""Offline checks for the archive bindings and the one-factor OSPI matrix."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/experiments"))
import ospi_sensitivity as scan


def write(path, document):
    data = (json.dumps(document) + "\n").encode()
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def fixture(root, change=None):
    """Produce a small pair of reports. Rebind changed records to exercise semantic checks."""
    offline = dict(schema_version=1, hardware_verified=False, deployable=False)
    worker = dict(**offline, external_access=False, scope="synthetic_mmio", repeat_matched=True,
                  cpu_model="Cortex-M7", wheel_sha256="9" * 64, images=[])
    common = dict(part="STM32H723ZET6", firmware="test", cube="test", flashed=False,
                  physical_protocol=None, measured_bandwidth=None)
    suite = dict(**offline, **common, kind="siant-h723-linux-lab", mmio="synthetic",
                 external_access=False, wheel_sha256=worker["wheel_sha256"], projects={})
    clocks = dict(**worker, kind="siant-h723-hal-clocks", assumed_hse_hz=25000000, flashed=False,
                  measured_hz=None)
    boot = dict(**worker, kind="cubemx-ospi-bind", cpu_model_verified=True, physical_protocol=None)
    boot["images"] = []
    nominal = dict(hse_hz=25000000, pll1=dict(m=5, n=104, p=1), cpu_hz=520000000,
                   ahb_hz=260000000, axi_hz=260000000, uart_hz=120000000, uart_source="PLL2_Q",
                   boost=False)
    for rx in (0, 2):
        name = f"ospi-rx{rx}"
        project = "ospi/" + name
        pins = {}
        for i, pin in enumerate("PD11 PD12 PE2 PD13 PE7 PE8 PE9 PE10 PF10 PG6".split()):
            signal = f"IO{i}" if i < 8 else ("CLK" if i == 8 else "NCS")
            pins[pin] = dict(pin=pin, port="P1", blocked_by=None, signal=f"OCTOSPIM_P1_{signal}",
                             af=9 if i in (0, 1, 2, 3, 8) else 10)
        hashes = {f"SiANT_H723ZE.{ext}": hashlib.sha256((name + ext).encode()).hexdigest()
                  for ext in ("bin", "elf", "hex")}
        vendor, ioc = str(rx) * 64, str(rx + 1) * 64
        resource = dict(**offline, **common, kind="cubemx-ospi-resources", controller="OCTOSPI1",
                        manager_port=1, clock_source="D1HCLK", kernel_hz=260000000, prescaler=4,
                        bus_hz=65000000, dqs=False, mdma_channel=0, mdma_request=22, pins=pins,
                        uart_rx_stream=rx, uart_tx_stream=1, package="LQFP144", build=dict(sha256=hashes),
                        vendor_tree_sha256=vendor, ioc_sha256=ioc,
                        command_resources=dict(clock=dict(**nominal, source="HSE", ahb_div=2,
                                                          provenance="synthetic-nominal")))
        image = dict(project=project, name=name, bin_sha256=hashes["SiANT_H723ZE.bin"],
                     nominal=dict(**nominal, actual_baud=3000000, brr=40, partition="00"),
                     st_readback=nominal,
                     octospi=dict(kernel="D1HCLK", divisor=4, nominal_hz=65000000, mdma_request=22,
                                  registers=dict(RCC_D1CCIPR=0, OCTOSPI1_DCR2=3, MDMA_C0TBR=22)))
        probe = dict(name=f"rx{rx}", bind_passed=True, external_access=False, hardware_verified=False,
                     checked=dict(pads=10, prescaler=4, mdma_request=22))
        if rx == 2 and change:
            change(resource, image, probe)
        digest = write(root / project / "ospi-resources.json", resource)
        suite["projects"][project] = dict(rx_stream=rx, runtime_linked=False, report_sha256=digest,
                                         source_sha256=vendor, ioc_sha256=ioc, sha256=hashes)
        boot["images"].append(dict(rx_stream=rx, resource_report_sha256=digest,
                                   vendor_tree_sha256=vendor, board_ioc_sha256=ioc, probe=probe))
        clocks["images"].append(image)
    suite["boot_sha256"] = dict(ospi=write(root / "ospi/resource-boot.json", boot))
    acceptance, verify = root / "acceptance.json", root / "verify-clocks.json"
    clocks["acceptance_sha256"] = write(acceptance, suite)
    write(verify, clocks)
    return acceptance, verify


class Sensitivity(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="ospi scan ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_matrix(self):
        saved = self.root / "copy"
        proof = scan.archive(*fixture(self.root), saved)
        self.assertEqual(proof, scan.archive(saved / "acceptance.json", saved / "verify-clocks.json"))
        self.assertEqual([r["rx_stream"] for r in proof["routes"]], [0, 2])
        self.assertEqual((proof["data_phase_upper_Bps"], proof["data_lines"]), (65000000, 8))
        points = list(scan.matrix(proof["data_phase_upper_Bps"]))
        self.assertEqual([(p, c.data) for p, c in points[::2]],
                         [(None, 64000000), (100, 65000000), (80, 52000000),
                          (50, 32500000), (25, 16250000)])
        self.assertEqual(len(points), 10)
        anchors = {}
        for _, case in points:
            hw, exp = scan.settings(case, self.root / "model", scan.location(self.root, case))
            self.assertEqual(hw["data"].pop("bandwidth_Bps"), case.data)
            self.assertEqual(hw["data"], dict(setup_ns=2000, turnaround_ns=500, channels_per_node=1))
            self.assertEqual((hw["command"]["baud"], hw["ddr"]["bandwidth_Bps"]), (3000000, 320000000))
            self.assertEqual(hw["fabric"], dict(window_count=8, window_bytes=65536))
            self.assertEqual((exp["windows_per_node"], exp["norm_policy"], exp["ledger"]),
                             (2, "resident", "digest"))
            self.assertEqual((exp["max_new_tokens"], exp["prompt_ids"]), (4, [504, 3575, 282, 4649, 314]))
            self.assertEqual(anchors.setdefault(case.schedule, (hw, exp)), (hw, exp))
        for (_, a), (_, b) in zip(points[::2], points[1::2]):
            self.assertEqual((a.schedule, b.schedule), ("pipeline", "paired"))
            self.assertEqual(dict(asdict(a), schedule=b.schedule, key=b.key), asdict(b))
        for value in (False, 65000000.0, 0, 64999999, 65000001):
            with self.assertRaises(ValueError):
                list(scan.matrix(value))

    def test_hashes(self):
        for target in ("acceptance.json", "ospi/resource-boot.json", "ospi/ospi-rx0/ospi-resources.json",
                       "ospi/ospi-rx2/ospi-resources.json"):
            paths = fixture(self.root)
            with (self.root / target).open("ab") as fd:
                fd.write(b" ")
            with self.subTest(target=target), self.assertRaises(ValueError):
                scan.archive(*paths)
        paths = fixture(self.root)
        bad = json.loads(paths[1].read_bytes())
        bad["images"].append(bad["images"][0])
        write(paths[1], bad)
        with self.assertRaises(ValueError):
            scan.archive(*paths)
        paths[1].write_text('{"images":[],"images":[]}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            scan.archive(*paths)

    def test_rebound_invalid(self):
        for change in (lambda r, i, p: r["pins"].pop("PE10"),
                       lambda r, i, p: r["pins"]["PD11"].update(signal="OCTOSPIM_P1_IO7"),
                       lambda r, i, p: r.update(manager_port=True),
                       lambda r, i, p: r.update(measured_bandwidth=64000000),
                       lambda r, i, p: r.update(uart_rx_stream=0),
                       lambda r, i, p: i.update(bin_sha256="0" * 64),
                       lambda r, i, p: i["octospi"].update(kernel="PLL2_Q"),
                       lambda r, i, p: i["octospi"]["registers"].update(OCTOSPI1_DCR2=4),
                       lambda r, i, p: i["nominal"].update(actual_baud=6000000),
                       lambda r, i, p: i["st_readback"].update(ahb_hz=320000000),
                       lambda r, i, p: p.update(bind_passed=False)):
            with self.subTest(line=change.__code__.co_firstlineno), self.assertRaises(ValueError):
                scan.archive(*fixture(self.root, change))

    def test_resource_boundaries(self):
        hw = dict(mcu=dict(axi_pool_bytes=32, dtcm_pool_bytes=16), ddr=dict(capacity_bytes=128))
        nodes = [dict(node=i, uart_busy_ns=10, dma_busy_ns=(i + 1) * 25, cpu_busy_ns=20,
                      axi_high_water_bytes=32, dtcm_high_water_bytes=16) for i in range(4)]
        summary = dict(sim_time_ns=100, nodes=nodes, ddr_busy_ns=10, ddr_utilization=0.1,
                       control_busy_ns=5, control_utilization=0.05, ddr_allocated_bytes=128,
                       window_occupancy_fraction=1.0, primary_ns=dict(cpu=80, wait=320))
        result = scan.utilization(summary, hw)
        self.assertEqual(result["dma_peak_fraction"], 1.0)
        self.assertEqual(result["dma_mean_fraction"], 0.625)
        for key, value in (("ddr_allocated_bytes", 129), ("ddr_busy_ns", 101),
                           ("primary_ns", dict(cpu=80, wait=321)), ("window_occupancy_fraction", 1.1)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                scan.utilization(dict(summary, **{key: value}), hw)
        for key, value in (("axi_high_water_bytes", 33), ("dtcm_high_water_bytes", 17),
                           ("dma_busy_ns", 101)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                extra = dict(nodes[-1], **{key: value})
                scan.utilization(dict(summary, nodes=nodes[:-1] + [extra]), hw)

    def test_intervals_and_ledger(self):
        steps = [dict(position=i, input_id=i, batch_count=1, start_ns=10 * i, end_ns=10 * (i + 1),
                      past_after=i + 1, first_batch=i + 1, last_batch=i + 1, failed_batch=None,
                      phase="prefill" if i < 5 else "decode", batches_bytes=15, batches_sha256="e" * 64)
                 for i in range(8)]
        summary = dict(token_times_ns=[50, 60, 70, 80], sim_time_ns=80, ttft_ns=50,
                       token_interval_median_ns=10, token_interval_p95_ns=10, tokens_per_second=1e8,
                       input_ids=list(range(8)), positions=steps, submitted_batches=8, batch_count=8,
                       request_frames=8, response_frames=8, batches_bytes=120, batches_file=None,
                       ledger="digest", frame_replayable=False, batches_sha256="d" * 64)
        scan.validate_timing(summary)
        for key, value in (("ttft_ns", 0), ("token_times_ns", [50, 60, 60, 80]),
                           ("tokens_per_second", 4e9 / 30), ("batches_bytes", 119),
                           ("frame_replayable", True), ("submitted_batches", 9)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                scan.validate_timing(dict(summary, **{key: value}))
        steps[-1]["last_batch"] = 9
        with self.assertRaises(ValueError):
            scan.validate_timing(summary)

    def test_invalid_cli(self):
        original = self.root / "keep"
        original.write_text("keep")
        for args in (["--check", self.root, "--jobs", "2"], ["--check", self.root, "--acceptance", "x"],
                     ["--output", self.root, "--images", ".", "--simulator", "missing",
                      "--clocks", "x", "--acceptance", "y"]):
            cmd = [sys.executable, "-B", scan.__file__, *args]
            p = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True, timeout=20)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(list(self.root.iterdir()), [original])
        self.assertEqual(original.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
