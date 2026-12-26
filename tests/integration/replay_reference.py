"""Pack ordered, independently computed SmolLM2 states in the firmware probe order."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from check_cluster_replay import REAL_IDS, ROOT, require


def fields(point):
    # Each layer has 3 KV heads. The firmware reads K and V consecutively for each head.
    require(len(point["layers"]) == 30, "missing SmolLM2 layers")
    for i, layer in enumerate(point["layers"]):
        require(layer["layer"] == i, "wrong layer order")
        yield layer["q"]
        yield layer["q_rope"]
        k = layer["k"].reshape(3, 64)
        v = layer["v"].reshape(3, 64)
        for key, value in zip(k, v, strict=True):
            yield key
            yield value
        yield layer["heads"]
        yield layer["h"]
        yield layer["x"]
    yield point["logits"]


def reference(path, positions):
    sys.path.insert(0, str(ROOT/"tools/reference"))
    import numpy as np
    from smollm2_cpu import Image, Sequence
    require(type(positions) is int and 1 <= positions <= len(REAL_IDS), "unsupported prefix")
    image = Image(path)
    seq = Sequence(image)
    states, combined = [], sha256()
    for index, token in enumerate(REAL_IDS[:positions]):
        point = seq.step(token)
        digest, size = sha256(), 0
        require(point["past_after"] == index+1 and point["input_id"] == token, "KV sequence advanced incorrectly")
        for values in fields(point):
            require(values.dtype == np.float32 and np.isfinite(values).all(), "invalid reference values")
            data = values.astype("<f4", copy=False).tobytes()
            digest.update(data)
            combined.update(data)
            size += len(data)
        require(size == 147072*4, "unexpected reference checkpoint size")
        states.append(dict(position=index, token=token, bytes=size, sha256=digest.hexdigest(),
                           top1=int(np.argmax(point["logits"]))))
    return dict(reference="siant-numpy-ordered-binary32-v1", numpy=np.__version__, positions=states,
                precision=image.precision, image_sha256=image.spec["image"]["sha256"],
                checkpoints_sha256=combined.hexdigest(), hardware_verified=False)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("manifest", type=Path)
    p.add_argument("positions", type=int, choices=range(1, len(REAL_IDS)+1))
    args = p.parse_args()
    print(json.dumps(reference(args.manifest, args.positions), allow_nan=False))
