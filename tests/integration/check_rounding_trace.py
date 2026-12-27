"""Small, dependency-free checks for mapping an F32 coordinate to its wire transactions."""
from io import BytesIO
from pathlib import Path
import hashlib
import json
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools"/"reference"))
from smollm2_interventions import ORDER, TORCH_ROOT, nearest_root, variants, verify_counts
from smollm2_provenance import trace, wire
from smollm2_residual import projection_key, split


def example(logits=False):
    tensor = "logits" if logits else "model.layers.12.x"
    n, base, y, x, g = (112 if logits else 2304), 562176512, 16854016, 16841728, 16847872
    key, window = "node.0.AXI.", "window.0.1965"
    alloc = [dict(id=tensor, key="DDR."+tensor, address=base, space="DDR", dtype="f32",
                  valid_bytes=196608 if logits else n, shape=[49152 if logits else 576])]
    for label, address, size in [("W", 16777216, 65536), ("X", x, 2304), ("Y", y, 6144), ("G", g, 2304)]:
        alloc.append(dict(key=key+label, node=0, address=address, space="AXI", valid_bytes=size))
    plan = dict(allocations=alloc, batch_count=5, positions=[dict(position=0, first_batch=1, last_batch=5)])
    steps = [dict(layers=[dict(producer_batch=5) for _ in range(30)])]
    diff = dict(position=0, field="logits" if logits else "x", index=3521 if logits else 116,
                layer=None if logits else 12)
    rows = [dict(position=0, batch=1, tx=dict(batch=1), writes=[])]
    first = 3500 if logits else 0
    program = [(0, 2835, 33 if logits else 35, [y, 16777216, x, 28, 576] if logits else [y, x, g, 576],
                [key+"W", key+"X"] if logits else [key+"X", key+"G"], [key+"Y"]),
               (128, 2849, 129, [0, 1965, n], [], [window]),
               (0, 2836, 17, [y, 0, 1965, n], [key+"Y"], [window]),
               (128, 2850, 130, [0, 1965, base+4*first, 0, n], [window], ["DDR."+tensor])]
    states = ["free", "output_reserved", "output_ready", "free"]
    for i, (ep, seq, op, args, reads, writes) in enumerate(program):
        num, fmt = i+2, int(i == 0)
        args += [0]*(7-len(args))
        request = struct.pack("<BBH7I", op, fmt, 0, *args)
        response = bytes.fromhex("0000ffff01000000")+bytes(24)
        tx = dict(status="OK", detail=0, failed_index=None, epoch=1, seq=seq, batch=num, endpoint=ep,
                  instructions=1, request_frames=1, response_frames=1, request_bytes=52, response_bytes=52,
                  ready_ns=i, start_ns=i, end_ns=i+1, data_write_bytes=n if op == 17 else 0,
                  ddr_write_bytes=n if op == 130 else 0, request_hex=wire(1, ep, 1, seq, request),
                  response_hex=wire(129, ep, 1, seq, response))
        windows = [] if not i else [dict(instruction=0, window=0, generation=1965, bytes=n, key=window,
                                         before=states[i-1], after=states[i])]
        rows.append(dict(batch=num, tx=tx, stage="lm_head" if logits else "ffn_residual", position=0,
                         node=0, endpoint=ep, endpoint_order=seq, predecessors=[num-1], layer=diff["layer"],
                         first_row=first if logits else None, rows=28 if logits else 0, tensor=tensor if i else "",
                         records=[dict(op=op, fmt=fmt, flags=0, args=args)], reads=reads, writes=writes,
                         windows=windows))
    return rows, plan, steps, diff


def run(rows, plan, steps, diff):
    raw = b"".join(json.dumps(r).encode()+b"\n" for r in rows)
    digest = trace(BytesIO(raw), plan, steps, [diff])
    if digest != hashlib.sha256(raw).hexdigest():
        raise AssertionError("ledger hash")
    return diff["producer"]


class GraphControls(unittest.TestCase):
    def test_nearest_binary32(self):
        self.assertTrue(nearest_root(1.0, 1.0))
        self.assertTrue(nearest_root(2.0, 1.4142135381698608))
        self.assertFalse(nearest_root(2.0, 1.4142136573791504))
        self.assertFalse(nearest_root(1.0, 1.0+2**-23))
        with self.assertRaises(ValueError):
            nearest_root(1.0, 1.0+2**-25)
        for x in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                nearest_root(x, 1.0)

    def test_halfway_even(self):
        # Construct the exact squares of midpoints between consecutive floats.
        for i in range(4):
            lo, hi = 1.0+i*2**-23, 1.0+(i+1)*2**-23
            x = ((lo+hi)/2)**2
            self.assertEqual(nearest_root(x, lo), i % 2 == 0)
            self.assertEqual(nearest_root(x, hi), i % 2 == 1)

    def test_scheduled_variants(self):
        choices = variants()
        self.assertEqual(len(set(choices)), len(choices))
        self.assertEqual((choices[0], choices[-1]), ((), TORCH_ROOT))
        for field in ORDER:
            self.assertIn(tuple(x for x in ORDER if x != field), choices)
        counts = dict(linear=7*30+1, rms=2*30+1, silu=30, table=1, attention=30)
        for selected in (ORDER, TORCH_ROOT):
            verify_counts(selected, counts)
            for name, value in (("rms", 60), ("linear", 210), ("table", True), ("attention", 31)):
                with self.assertRaises(ValueError):
                    verify_counts(selected, dict(counts, **{name: value}))
        with self.assertRaises(ValueError):
            verify_counts((), {"linear": 1})


class Residual(unittest.TestCase):
    def test_last_dot_rounding(self):
        # Nearest-even loses the 1 when added after 2**24. Pairing the large
        # opposite values first preserves it on exactly the same input.
        data = [1, 1, 1]
        result = split([2**24, 1, -2**24], (data, 0, 1, 1), (data, 0, 0, 0))
        self.assertEqual(result["inherited"], 0)
        self.assertEqual(result["local"], 1)
        self.assertEqual(result["same_input_delta"], 1)
        self.assertEqual(result["terms"]["ordered_dot_rounding_subtracted"], 1)
        self.assertEqual(sum(map(int, result["numerators"].values())), 1)

    def test_mixed(self):
        result = split([0.25, 1.5], ([8, 4], 4, 8, 12), ([2, 1], 12, 2, 14))
        self.assertEqual(result["inherited"], -2)
        self.assertEqual(result["terms"]["projection_input"], 6)
        self.assertEqual(result["terms"]["residual_input"], -8)
        self.assertEqual(result["local"], 0)
        self.assertEqual(result["same_input_delta"], 0)

    def test_residual_rounding(self):
        # Exactly half an ulp at 1.0 is lost in one residual and preserved in the other.
        result = split([1.0], ([2**-24], 1, 2**-24, 1), ([2**-24], 0, 2**-24, 2**-24))
        self.assertEqual(result["inherited"], 1)
        self.assertEqual(result["local"], -2**-24)
        self.assertEqual(result["denominator_power"], 24)
        self.assertEqual(int(result["numerators"]["eager_add_rounding"]), -1)

    def test_invalid(self):
        ok = ([1], 0, 1, 1)
        for wrong in (([1, 2], 0, 1, 1), ([2], 0, 1, 1), ([1], 1, 1, 1),
                      ([float("nan")], 0, 1, 1), ([0.1], 0, 1, 1)):
            with self.assertRaises(ValueError):
                split([1], ok, wrong)
        with self.assertRaises(ValueError):
            split([], ok, ok)
        for layer, field in ((None, "h"), (0, "logits"), (30, "x"), (1, "k")):
            with self.assertRaises(ValueError):
                projection_key(dict(layer=layer, field=field), "lm")

    def test_projection_keys(self):
        for layer, field, key in ((None, "logits", "lm"), (0, "h", "model.layers.0.self_attn.o_proj.weight"),
                                  (29, "x", "model.layers.29.mlp.down_proj.weight")):
            self.assertEqual(projection_key(dict(layer=layer, field=field), "lm"), key)


class Ledger(unittest.TestCase):
    def test_residual(self):
        proof = run(*example())
        self.assertEqual(proof["transactions"][0]["request_hex"],
                         "534100010100010001000000130b000023010000002c010100fc000100140101"
                         "400200000000000000000000000000003c47193d")
        self.assertEqual((proof["compute_batch"], proof["flush_batch"]), (2, 5))
        self.assertEqual(proof["ddr_address"], 562176976)
        self.assertEqual(proof["local_address"], 16854016+4*116)

    def test_tile_edges(self):
        for index in [3500, 3521, 3527]:
            rows, plan, steps, diff = example(True)
            diff["index"] = index
            proof = run(rows, plan, steps, diff)
            self.assertEqual(proof["ddr_address"], 562176512+4*index)
            self.assertEqual(proof["offset_bytes"], 4*(index-3500))
            self.assertEqual(proof["operation"], "GEMV")

    def test_another_node(self):
        rows, plan, steps, diff = example(True)
        rows, plan = json.loads(json.dumps([rows, plan]).replace("node.0.", "node.2.").replace(
            "window.0.", "window.2."))
        for a in plan["allocations"][1:]:
            a["node"] = 2
        for row in rows[1:]:
            row["node"] = 2
            tx, ins = row["tx"], row["records"][0]
            row["endpoint"] += 2
            tx["endpoint"] = row["endpoint"]
            if row["windows"]:
                row["windows"][0]["window"] = 2
                ins["args"][int(ins["op"] == 17)] = 2
            tx["request_hex"] = wire(1, tx["endpoint"], 1, tx["seq"],
                                     struct.pack("<BBH7I", ins["op"], ins["fmt"], 0, *ins["args"]))
            tx["response_hex"] = wire(129, tx["endpoint"], 1, tx["seq"], bytes.fromhex("0000ffff01000000")+bytes(24))
        proof = run(rows, plan, steps, diff)
        self.assertEqual([t["endpoint"] for t in proof["transactions"]], [2, 130, 2, 130])

    def test_integrity(self):
        for name, change in [
            ("order", lambda r, a, s, d: r[3].update(batch=2)),
            ("dependency", lambda r, a, s, d: r[2].update(predecessors=[1])),
            ("address", lambda r, a, s, d: a["allocations"][0].update(address=1)),
            ("position", lambda r, a, s, d: d.update(position=1)),
            ("window", lambda r, a, s, d: r[3]["windows"][0].update(generation=1966)),
            ("short STORE", lambda r, a, s, d: r[3]["tx"].update(data_write_bytes=112)),
            ("stale marker", lambda r, a, s, d: s[0]["layers"][12].update(producer_batch=4)),
            ("status", lambda r, a, s, d: r[4]["tx"].update(status="FAULT")),
            ("response", lambda r, a, s, d: r[2]["tx"].update(response_hex=r[1]["tx"]["response_hex"])),
            ("request CRC", lambda r, a, s, d: r[1]["tx"].update(request_hex=r[1]["tx"]["request_hex"][:-2]+"00")),
            ("format", lambda r, a, s, d: r[1]["records"][0].update(flags=1)),
            ("shape", lambda r, a, s, d: a["allocations"][0].update(shape=[1152])),
            ("missing", lambda r, a, s, d: r[4].update(writes=[])),
            ("truncation", lambda r, a, s, d: r.pop()),
            ("overlap", lambda r, a, s, d: r[4]["tx"].update(start_ns=0, ready_ns=0)),
            ("unsupported", lambda r, a, s, d: d.update(field="q")),
        ]:
            with self.subTest(name=name):
                args = example()
                change(*args)
                with self.assertRaises(ValueError):
                    run(*args)

    def test_reencoded_bad_address(self):
        rows, plan, steps, diff = example(True)
        args = rows[4]["records"][0]["args"]
        args[2] += 4
        rows[4]["tx"]["request_hex"] = wire(1, 128, 1, 2850, struct.pack("<BBH7I", 130, 0, 0, *args))
        with self.assertRaisesRegex(ValueError, "inconsistent address"):
            run(rows, plan, steps, diff)

    def test_outside(self):
        for index in [3499, 3528, -1, 49152]:
            rows, plan, steps, diff = example(True)
            diff["index"] = index
            with self.assertRaises(ValueError):
                run(rows, plan, steps, diff)


if __name__ == "__main__":
    unittest.main()
