"""Run one real three-route Tiny session and ensure altered proof fields are rejected."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import tempfile

from feedback_matrix import check_record, read_json, require


def check(row):
    return check_record(row, "tiny-dense", "w8a8", "pipeline", {})


def mutations(row):
    check(row)
    for path, value in [
        (("transport",), "direct"), (("timed",), True), (("config", "max_new_tokens"), 2),
        (("config", "prompt_ids", 0), 3), (("posthoc", "replay_sha256"), "1"*64),
        (("host", "input_ids", -1), 0), (("host", "steps", -1, "top1"), 1),
        (("host", "mcu_bytes", "received"), 0), (("host", "workload_by_endpoint", "0"), True),
        (("host", "steps", 3, "phase"), "prefill"), (("host", "logits_address"), 1 << 30),
        (("reference", "numeric_valid"), False), (("reference", "predictions", 0), 1),
        (("arm", 1, "extra", "uart_wraps"), -1), (("arm", 0, "extra", "arm_segments"), 0),
        (("arm", 2, "image", "uart_rx_stream"), 0), (("arm", 1, "image", "deployable"), True),
        (("arm", 2, "extra", "transport_sha256"), "0"*64), (("arm", 0, "extra", "cpu_model"), 11),
        (("arm",), row["arm"][:2]),
    ]:
        changed = deepcopy(row)
        here = changed
        for key in path[:-1]:
            here = here[key]
        here[path[-1]] = value
        try:
            check(changed)
        except ValueError:
            continue
        raise AssertionError(f"accepted altered field {path}")
    # Even an equal override hides whether the values came from the live comparison.
    changed = deepcopy(row)
    changed["arm"][0]["extra"]["frames"] = row["host"]["frames"]
    try:
        check(changed)
    except ValueError:
        return
    raise AssertionError("allowed a duplicate common counter")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp)/"record.json"
        require(Path(sys.argv[1]).resolve() == Path(__file__).resolve().with_name("check_feedback.py"),
                "unexpected test entry")
        subprocess.run([sys.executable, "-B", *sys.argv[1:], "--output", output], check=True, timeout=570)
        mutations(read_json(output.read_bytes()))
        print("Verified three routes, rejected 21 inconsistent records")
