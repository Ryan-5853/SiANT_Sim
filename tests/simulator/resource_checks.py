"""Independent invariants for overlapping work and mutually exclusive node time."""
import random
import sys

KEYS = ("cpu", "wait", "dma", "frame_serial", "ddr_contention",
        "port_busy", "window_not_ready", "barrier", "idle")


def interval_cases(t, bindir):
    sys.path.insert(0, str(bindir))
    from siant_profile import account, service

    # A nanosecond-by-nanosecond oracle for intersections, simultaneous
    # starts, queues, an aborted transfer and an in-frame retry pause.
    rng = random.Random(173)
    for case in range(100):
        pending = bool(case % 2)
        expected = dict.fromkeys(KEYS, 0)
        actual = dict.fromkeys(KEYS, 0)
        spans, occupied = [], [set() for _ in range(53)]
        for source, label in (("cpu", "cpu"), ("wait", "wait"), ("data", "dma"),
                              ("control", "frame_serial"), ("uart_tx", "frame_serial"),
                              ("uart_rx", "frame_serial"), ("ddr", "window_not_ready")):
            ready = rng.randrange(0, 50)
            first = rng.randrange(ready, ready + 8)
            last = rng.randrange(first, first + 17)
            service(spans, source, ready, first, last)
            for i in range(53):
                if first <= i < last:
                    occupied[i].add(label)
                if source not in ("wait", "cpu") and ready <= i < first:
                    occupied[i].add("ddr_contention" if source == "ddr" else "port_busy")
        if not pending:
            spans.append((13, 31, 8))
            for i in range(13, 31):
                occupied[i].add("barrier")
        rng.shuffle(spans)
        for active in occupied:
            name = next((k for k in KEYS if k in active), "frame_serial" if pending else "idle")
            expected[name] += 1
        account(spans, 0, 53, actual, 7 if pending else 9)
        t.assertEqual(expected, actual)
    counts = dict.fromkeys(KEYS, 0)
    account([(3, 6, 3), (6, 8, 4), (8, 22, 6), (25, 28, 3)], 0, 30, counts)
    t.assertEqual((counts["frame_serial"], counts["ddr_contention"],
                   counts["window_not_ready"], counts["idle"]), (6, 2, 14, 8))


def resource_checks(t, run, model):
    elapsed = run["sim_time_ns"]
    t.assertLessEqual(run["host_dispatch_busy_ns"], elapsed)
    t.assertGreaterEqual(run["host_dispatch_wait_ns"], 0)
    t.assertEqual(run["host_dispatch_utilization"],
                  run["host_dispatch_busy_ns"] / elapsed if elapsed else None)
    if not run["host_dispatches"]:
        t.assertEqual(run["host_dispatch_busy_ns"], 0)
    nodes = run["nodes"]
    for n in nodes:
        parts = n["primary_ns"]
        t.assertEqual(set(parts), set(KEYS))
        t.assertTrue(all(type(value) is int and value >= 0 for value in parts.values()))
        t.assertEqual(sum(parts.values()), elapsed)
        t.assertEqual(parts["cpu"], n["cpu_busy_ns"])
        t.assertLessEqual(parts["dma"], n["dma_busy_ns"])
        t.assertLessEqual(parts["wait"], n["wait_ns"])
        t.assertLessEqual(n["longest_window_ns"], elapsed)
        for pool in ("axi", "dtcm"):
            t.assertLessEqual(n[pool + "_valid_bytes"], n["peak_" + pool + "_bytes"])
            t.assertLessEqual(n["peak_" + pool + "_bytes"], n[pool + "_high_water_bytes"])
    t.assertEqual(run["primary_ns"],
                  {k: sum(n["primary_ns"][k] for n in nodes) for k in KEYS})
    t.assertEqual(run["longest_window_ns"], max(n["longest_window_ns"] for n in nodes))
    t.assertEqual(run["executed_macs"], run["macs"])
    if model == "gemv":
        committed = run["rows"] * 4096 if run["status"] == "OK" else None
        if committed:
            t.assertEqual(run["weight_read_factor"], 1)
            t.assertEqual(run["weight_read_bytes"], run["rows"] * 4100)
    else:
        n = run["past"]
        # Independently enumerated model coefficients and attention heads.
        weights, per_key = (20480, 2 * 2 * 4 * 8) if model == "tiny" else (134479872, 30 * 2 * 9 * 64)
        committed = n * weights + per_key * sum(range(1, n + 1))
        if n:
            t.assertEqual(run["weight_read_factor"],
                          run["weight_read_bytes"] / run["distinct_weight_bytes"])
        else:
            t.assertIsNone(run["weight_read_factor"])
    t.assertEqual(run["effective_macs"], committed)
    if committed is None or not elapsed:
        t.assertIsNone(run["effective_macs_per_second"])
    else:
        t.assertEqual(run["effective_macs_per_second"], committed * 10**9 / elapsed)
    if run["status"] == "OK":
        t.assertEqual(committed, run["macs"])
