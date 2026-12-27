"""Check archived direct, native UART, and generated HAL runs against the same C/CPU data."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from check_hal_feedback import match_native, negative_checks, verify
from feedback_matrix import collect, same
from siant_image import checked_open, read_json, require


def read_record(path):
    with checked_open(path, limit=1 << 20) as src:
        data = src.read(1 << 20)
    return read_json(data), sha256(data).hexdigest()


def compare(native, hal, suite, *, tiny_only=False, negatives=False):
    result = collect(native, tiny_only)
    headers = {}
    hal_inputs = {}
    for case in result["cases"]:
        for combo in case["schedules"]:
            stem = case["name"] + "-" + combo["schedule"]
            baseline, digest = read_record(native/(stem+".json"))
            require(result["inputs"][stem+".json"] == digest, "native file changed while reading")
            nodes = None
            for rx in (0, 2):
                path = hal/f"{stem}-rx{rx}.json"
                record, hal_inputs[path.name] = read_record(path)
                verify(record, suite, rx)
                if negatives:
                    negative_checks(record, suite, rx)
                match_native(record, baseline)
                header = record["hal"]["image"]
                same(header, headers.setdefault(str(rx), header), "HAL rebuild changed")
                require(header["sdk_sha256"] == result["images"]["direct"]["sdk_sha256"] and
                        header["drivers"] == result["images"]["direct"]["drivers"], "mixed SDKs")
                evidence = record["hal"]["extra"]["hal19"]["nodes"]
                common = [dict(node=n["node_id"], frames=n["uart_replies"], wraps=n["uart_wraps"],
                               received=n["uart_received"], commits=n["commits"], segments=n["segments"],
                               read_bytes=n["read_bytes"], write_bytes=n["write_bytes"],
                               register_trace_sha256=n["register_trace_sha256"]) for n in evidence]
                if nodes is not None:
                    same(common, nodes, "RX choice changed OSPI or UART traffic")
                nodes = common
            combo["hal_nodes"] = nodes

    require(headers["0"]["elf_sha256"] != headers["2"]["elf_sha256"], "duplicate HAL images")
    result.update(schema="siant-feedback-routes-v1", hal_inputs=hal_inputs, hal_images=headers)
    for name in ("tiny", "smollm2"):
        counts = result[name]
        counts["native_routes"] = counts["routes"]
        counts["hal_routes"] = counts["cases"]*2
        counts["routes"] = counts["native_routes"] + counts["hal_routes"]
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--native", type=Path, required=True, help="check_feedback.py results, --transport all")
    p.add_argument("--hal", type=Path, required=True, help="check_hal_feedback.py results for both streams")
    p.add_argument("--suite", type=Path, required=True, help="the original Linux HAL suite")
    p.add_argument("--tiny-only", action="store_true")
    results = p.add_mutually_exclusive_group()
    results.add_argument("--output", type=Path)
    results.add_argument("--expect", type=Path, help="compare the complete recomputed table with an archive")
    p.add_argument("--negative-checks", action="store_true", help="exercise count and binding errors on every HAL report")
    args = p.parse_args()
    result = compare(args.native, args.hal, args.suite, tiny_only=args.tiny_only, negatives=args.negative_checks)
    if args.expect:
        same(result, read_record(args.expect)[0], "archived feedback routes differ")
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2, allow_nan=False)
            out.write("\n")
    print(json.dumps({k: result[k] for k in ("tiny", "smollm2")}))


if __name__ == "__main__":
    main()
