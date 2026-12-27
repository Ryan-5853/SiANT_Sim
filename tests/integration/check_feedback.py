"""Exercise closed-loop greedy decoding and cross-check it after the session ends."""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import struct
import sys
import tempfile

import check_cluster_replay as host
import check_arm_replay as arm
from replay_reference import fields
from siant_image import BALANCE_CONVERTER, ROW_CONVERTER, canonical, load_manifest, read_json, require

ROOT = host.ROOT
sys.path.insert(0, str(ROOT/"tools/reference"))
sys.path.insert(0, str(ROOT/"tests/firmware"))
import replay

sys.modules["fw_replay"] = replay
import firmware_feedback as live

ROUTES = {"host": (), "direct": (None,), "rx0": (0,), "rx2": (2,), "all": (None, 0, 2)}
SCHEMA = "siant-firmware-feedback-v1"


def verify_chain(config, result):
    real = config["model"] == "smollm2"
    prompt, eos = config["prompt_ids"], config["eos_id"]
    vocab, reads, size = (49152, 333, 588288) if real else (64, 19, 1792)
    ids, generated, steps = result["input_ids"], result["generated_ids"], result["steps"]
    require(result["ok"] is True and result["hardware_verified"] is result["deployable"] is False and
            result["sampling"] == "host_greedy_cluster_ddr_f32le" and result["vocab"] == vocab and
            result["model_id"] == (host.MODEL if real else config["model"]) and
            all(result[k] == config[k] for k in ("precision", "schedule", "image_sha256")), "wrong source")
    require(canonical(prompt) == canonical(live.PROMPTS[config["model"]])
            and canonical(eos) == canonical(live.EOS[config["model"]])
            and type(config["max_new_tokens"]) is int and config["max_new_tokens"] == 3 and 1 <= len(generated) <= 3 and
            all(type(n) is int and 0 <= n < vocab for n in ids + generated) and
            ids == prompt + generated[:-1] and len(ids) == len(steps) == result["positions"] and
            generated == [s["top1"] for s in steps[len(prompt)-1:]], "wrong feedback history")
    require(eos not in generated[:-1] and
            (result["stop_reason"] == "eos" if generated[-1] == eos else
             result["stop_reason"] == "max_new_tokens" and len(generated) == 3), "wrong stop condition")
    require(result["checkpoints"] == reads * len(ids) and result["checkpoint_bytes"] == size * len(ids)
            and sum(s["batches"] for s in steps) == result["workload_batches"], "coverage gap")
    for n, step in enumerate(steps):
        require(type(step["position"]) is type(step["input_id"]) is int
                and step["position"] == n and step["phase"] == ("prefill" if n < len(prompt) else "decode")
                and step["input_id"] == ids[n] and step["bytes"] == size and step["checkpoints"] == reads
                and type(step["batches"]) is int and step["batches"] > 0, "incorrect step")
        a, b = (step[k] for k in ("top1", "top2"))
        values = [struct.unpack("<f", bytes.fromhex(step[k]))[0] for k in ("top1_f32le", "top2_f32le")]
        require(all(type(i) is int and 0 <= i < vocab for i in (a, b)) and a != b and
                all(map(math.isfinite, values)) and (values[0] > values[1] or
                (values[0] == values[1] and a < b)), "incorrect top two")
        for key in ("sha256", "logits_sha256"):
            require(len(step[key]) == 64 and bytes.fromhex(step[key]).hex() == step[key], "bad step digest")


def reference_inputs(config):
    """Start each independent CPU decoder with a private copy of the prompt."""
    return list(config["prompt_ids"])


def advance(config, inputs, i, top1):
    if i + 1 == len(inputs) and top1 != config["eos_id"] and \
            len(inputs) < len(config["prompt_ids"]) + config["max_new_tokens"] - 1:
        inputs.append(top1)


def real_reference(manifest, config, result):
    import numpy as np
    from smollm2_cpu import Image, Sequence

    image = Image(manifest)
    require(image.precision == config["precision"] and image.spec["image"]["sha256"] == config["image_sha256"],
            "changed reference image")
    seq = Sequence(image)
    inputs, summary, digest = reference_inputs(config), [], sha256()
    for i, token in enumerate(inputs):
        point = seq.step(token)
        require(point["past_after"] == i+1 and point["input_id"] == token, "wrong CPU history")
        state = sha256()
        size = 0
        for arr in fields(point):
            require(arr.dtype == np.float32 and np.isfinite(arr).all(), "invalid reference")
            data = arr.astype("<f4", copy=False).tobytes()
            size += len(data)
            state.update(data)
            digest.update(data)
        logits = point["logits"].reshape(-1)
        require(size == 588288 and len(logits) == 49152, "CPU extent changed")
        top1, top2 = map(int, np.argsort(-logits, kind="stable")[:2])
        advance(config, inputs, i, top1)
        summary.append(dict(position=i, input_id=token, bytes=size, top1=top1, top2=top2,
                            top1_f32le=struct.pack("<f", logits[top1]).hex(),
                            top2_f32le=struct.pack("<f", logits[top2]).hex(),
                            sha256=state.hexdigest(), logits_sha256=sha256(data).hexdigest()))
    require(inputs == result["input_ids"] and digest.hexdigest() == result["checkpoints_sha256"],
            "ordered CPU state or input history differs")
    for expected, actual in zip(summary, result["steps"], strict=True):
        require(all(actual[k] == v for k, v in expected.items()), "ordered CPU position differs")
    return dict(kind="siant-numpy-ordered-binary32-v1", numpy=np.__version__, states=summary,
                checkpoints_sha256=digest.hexdigest(), elements=147072*len(summary))


def tiny_state(raw, i, token):
    # Two layers, each with Q, rotated Q, two (K,V) heads, attention output, H and X.
    data = iter(struct.unpack("<448f", raw))

    def take(n):
        return [next(data) for _ in range(n)]

    layers = []
    for j in range(2):
        q, rotated = take(32), take(32)
        k0, v0, k1, v1 = take(8), take(8), take(8), take(8)
        layers.append(dict(layer=j, q=q, q_rope=rotated, k=k0+k1, v=v0+v1,
                           heads=take(32), h=take(32), x=take(32)))
    return dict(position=i, input_id=token, past_after=i+1, layers=layers, logits=take(64))


def tiny_reference(path, config, result):
    from tiny import Decoder, compare

    cpu = Decoder(config["model"], config["precision"])
    inputs, expected, actual, predictions = reference_inputs(config), [], [], []
    for i, _ in enumerate(inputs):
        point = cpu.last(inputs[:i+1])
        wanted = point["logits"].index(max(point["logits"]))
        advance(config, inputs, i, wanted)
        expected.append(point)
        predictions.append(wanted)
    require(inputs == result["input_ids"] and predictions == [s["top1"] for s in result["steps"]],
            "cache-free Tiny predictions differ")
    state = bytearray()
    with path.open("rb") as stream:
        for raw in stream:
            row = read_json(raw)
            if not row["command"].startswith("R "):
                continue
            state.extend(bytes.fromhex(row["expected"]))
            if len(state) == 1792:
                i = len(actual)
                require(i < len(inputs) and sha256(state).hexdigest() == result["steps"][i]["sha256"]
                        and sha256(state[-256:]).hexdigest() == result["steps"][i]["logits_sha256"],
                        "Tiny bytes differ from readback")
                actual.append(tiny_state(state, i, inputs[i]))
                state.clear()
    check = compare(actual, expected)
    require(not state and check["numeric_valid"] and check["elements"] == 448*len(inputs), "Tiny CPU mismatch")
    return dict(kind="siant-tiny-cache-free", predictions=predictions, **check)


def posthoc(args, config, result, converter):
    """After stopping, export exactly those input IDs and compare the entire original C replay."""
    with tempfile.TemporaryDirectory(prefix="siant-posthoc-", dir=args.scratch) as temp:
        dst = Path(temp)/"serial"
        ids = result["input_ids"]
        options = ["--model", args.model, "--precision", args.precision, "--schedule", args.schedule,
                   "--ids", ",".join(map(str, ids)), "--output", dst]
        if args.manifest:
            options += ["--manifest", args.manifest]
        host.run(args.exporter, options)
        raw = (dst/"metadata.json").read_bytes()
        meta = read_json(raw)
        baseline = read_json(host.run(ROOT/"tests/firmware/replay.py", [args.driver, dst, "--progress", "0"]))
        require(baseline.pop("metadata_sha256") == sha256(raw).hexdigest() and baseline["ok"] is True,
                "posthoc replay failed")
        require(all(key in result and canonical(result[key]) == canonical(value)
                    for key, value in baseline.items()), "live stream differs from posthoc replay")
        require(meta["input_ids"] == ids and meta["norm_policy"] == "stream" and
                all(meta[key] == result[key] for key in ("image_sha256", "precision", "schedule", "model_id",
                                                         "workload_batches", "layout_sha256", "replay_sha256")),
                "unexpected posthoc metadata")
        # The old Tiny pipeline regression counts are for five full positions.
        if args.model != "tiny-zero":
            host.verify(meta, baseline, args.model, args.precision, args.schedule, ids, True,
                        balanced=converter == BALANCE_CONVERTER, row_fit=converter == ROW_CONVERTER)
        else:
            index = host.KINDS.index(args.precision)
            require(result["seed_bytes"] == host.STATS["tiny"][index][1] and ids == [2, 5, 0]
                    and result["generated_ids"] == [0] and result["stop_reason"] == "eos"
                    and result["workload_batches"] == {"pipeline": [1727, 2096, 2096],
                                                       "paired": [1242, 1404, 1404]}[args.schedule][index],
                    "short Tiny run changed")
        tape = dst/"replay.jsonl"
        require(arm.byte_counts(tape) == result["mcu_bytes"], "MCU wire traffic differs")
        ref = real_reference(args.manifest, config, result) if args.manifest else tiny_reference(tape, config, result)
        return dict(metadata_sha256=sha256(raw).hexdigest(), replay_sha256=baseline["replay_sha256"],
                    checkpoints_sha256=baseline["checkpoints_sha256"], replies_sha256=baseline["replies_sha256"]), ref


def configuration(args):
    require(bool(args.manifest) == (args.model == "smollm2"), "only SmolLM2 needs a manifest")
    require((args.transport == "host" and not (args.st_root or args.wheel)) or
            (args.transport != "host" and args.st_root and args.wheel), "specify ST and wheel for ARM only")
    image = converter = digest = None
    if args.manifest:
        spec = load_manifest(args.manifest)
        require(spec["precision"] == args.precision, "wrong image")
        converter = spec["converter"]
        image = args.manifest.absolute().with_name("weights.bin")
        digest = spec["image"]["sha256"]
    config = dict(model=args.model, precision=args.precision, schedule=args.schedule,
                  prompt_ids=list(live.PROMPTS[args.model]), eos_id=live.EOS[args.model],
                  max_new_tokens=3, image_sha256=digest)
    return config, image, converter


def run(args):
    require(not args.output or not args.output.exists(), "output exists")
    config, image, converter = configuration(args)
    engine = args.engine.absolute()
    result = live.execute(engine, image, config, replay.load_driver(args.driver), replay.Cluster)
    verify_chain(config, result)
    print("host", args.model, args.precision, args.schedule, result["generated_ids"],
          result["checkpoints_sha256"], flush=True)
    replayed, reference = posthoc(args, config, result, converter)
    print("matched", reference["kind"], reference["elements"], result["stop_reason"], flush=True)
    routes = []
    if args.transport != "host":
        sys.path.insert(0, str(ROOT/"tests/firmware/port"))
        from feedback_port import run_arm
        for rx in ROUTES[args.transport]:
            info, evidence = run_arm(engine, args.manifest.absolute() if args.manifest else None, config,
                                     args.st_root.absolute(), args.wheel.absolute(), rx)
            verify_chain(config, evidence)
            arm.compare(info, evidence, result, rx, result["mcu_bytes"])
            extra = {k: v for k, v in evidence.items() if k not in result}
            if routes:
                require(extra["transport_sha256"] == routes[0]["extra"]["transport_sha256"],
                        "transport changed the data")
            routes.append(dict(image=info, extra=extra))
            print("matched ARM", rx, evidence["arm_frames"], evidence["transport_sha256"], flush=True)
    report = dict(schema=SCHEMA, config=config, converter=converter, transport=args.transport,
                  host=result, posthoc=replayed, reference=reference, arm=routes,
                  hardware_verified=False, deployable=False, timed=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(report, file, indent=2, allow_nan=False)
            file.write("\n")
    return report


def arguments():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--engine", type=Path, required=True, help="trusted build of siant-feedback-engine")
    p.add_argument("--driver", type=Path, required=True, help="trusted build of libsiant-fw-replay.so")
    p.add_argument("--exporter", type=Path, required=True, help="trusted build of siant-export-replay")
    p.add_argument("--model", choices=tuple(live.PROMPTS), required=True)
    p.add_argument("--precision", choices=host.KINDS, required=True)
    p.add_argument("--schedule", choices=("pipeline", "paired"), required=True)
    p.add_argument("--manifest", type=Path, help="locked SmolLM2 manifest.json")
    p.add_argument("--transport", choices=tuple(ROUTES), default="host")
    p.add_argument("--st-root", type=Path)
    p.add_argument("--wheel", type=Path)
    p.add_argument("--scratch", type=Path, help="parent for a temporary export (up to 1.2 GiB)")
    p.add_argument("--output", type=Path, help="fresh file for the compact report")
    return p


if __name__ == "__main__":
    run(arguments().parse_args())
