"""Build a small, self-contained ISA 7.2 capture. No host model or hardware."""
from hashlib import sha256
import json
import struct

from test_compute import frame, instruction, X
from test_replay import ENDPOINTS, N, expected


def gemv(folder):
    folder.mkdir()

    def write(name, data):
        (folder / name).write_bytes(data)
        return sha256(data).hexdigest()

    records = []

    def emit(label, request, reply):
        if isinstance(request, bytes):
            request, reply = request.hex(), reply.hex()
        records.append(dict(command=request, expected=reply, label=label))

    for epoch in (0, 1):
        for ep in ENDPOINTS:
            op = 3 - epoch
            emit(f"startup {ep}", frame(ep, epoch, 0, [instruction(op)]), expected(ep, 0, op, epoch))

    def batch(label, ep, seq, *ops):
        ack = struct.pack("<HHI24x", 0, 65535, len(ops))
        emit(label, frame(ep, 1, seq, ops), frame(ep, 1, seq, [ack], kind=129))

    emit("W", "W 0 " + struct.pack("<6f", 1, 2, 3, -1, 0, 4).hex(), "ok")
    emit("x", "W 32 " + struct.pack("<3f", 2, -1, 3).hex(), "ok")
    batch("prefetch W", 128, 1, instruction(0x80, 0, 1, 0, 0, 24))
    batch("prefetch x", 128, 2, instruction(0x80, 1, 1, 32, 0, 12))
    batch("load and multiply", 0, 1, instruction(0x10, X, 0, 1, 24),
          instruction(0x14, X + 32, 1, 1, 12, 1), instruction(4, 1),
          instruction(0x21, X + 64, X, X + 32, 2, 3, fmt=1))
    batch("reserve y", 128, 3, instruction(0x81, 2, 1, 8))
    batch("store y", 0, 2, instruction(0x11, X + 64, 2, 1, 8))
    batch("flush y", 128, 4, instruction(0x82, 2, 1, 64, 0, 8))
    emit("committed y", "R 64 8", struct.pack("<2f", 9, 10).hex())

    sizes = [(0, 24), (32, 12), (64, 8)]
    layout = dict(nodes=2, axi_bytes=262144, dtcm_bytes=98304, windows=4, window_bytes=N,
                  ddr_bytes=96, objects=[dict(offset=at, bytes=n, writable=at == 64) for at, n in sizes])
    payload = b"".join(json.dumps(r).encode() + b"\n" for r in records)
    meta = dict(schema_version="0.1", isa_version="0.1", numeric=True, timed=False,
                model_id="isa-7.2", precision="f32", positions=1, input_ids=[0],
                locals=[dict(address=X + at, bytes=n, allocated_bytes=32) for at, n in sizes],
                commands=len(records), workload_batches=6, seed_bytes=36, checkpoint_bytes=8,
                ddr_capacity_bytes=96, windows_per_node=2,
                replay_sha256=write("replay.jsonl", payload),
                layout_sha256=write("layout.json", json.dumps(layout).encode()))
    write("metadata.json", json.dumps(meta).encode())
