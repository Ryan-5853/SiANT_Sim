"""Isolated plumbing self-check only. Does not compute, store or supply generated tokens."""
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import zlib


def execute(engine, image, config, driver, factory):
    assert engine == Path("/fixtures/siant-feedback-engine") and image is None
    assert config["model"] == "tiny-dense" and config["prompt_ids"] == [2, 5, 7]
    assert not os.environ.get("SIANT_HOST_SENTINEL")
    assert not Path("/home").exists() and not Path("/bin/sh").exists()
    assert Path.cwd() == Path("/tmp") and not list(Path.cwd().iterdir())
    assert {line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]} <= {"lo"}
    files = {f.name for f in engine.parent.iterdir()}
    expected = {"model.py", "fw_replay.py", "arm_cluster.py", "firmware_feedback.py", "port.json",
                "port.elf", "peer.so", "config.json", engine.name}
    assert files == expected or files == expected | {"native_uart.py"}
    assert os.statvfs(engine.parent).f_flag & os.ST_RDONLY
    assert os.statvfs("/package").f_flag & os.ST_RDONLY
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        assert directory.parent == Path("/tmp") and not list(directory.iterdir())
        with subprocess.Popen([engine], cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            data, _ = proc.communicate(b"probe\n", timeout=5)
            assert proc.returncode == 0 and data == b"ok\n"
        assert json.loads((directory/"layout.json").read_bytes()) == {"probe": True}

    # Only REPORT and RESET, with no image bytes or output tokens.
    layout = dict(nodes=4, windows=8, window_bytes=65536, axi_bytes=262144, dtcm_bytes=98304, ddr_bytes=64,
                  objects=[dict(offset=0, bytes=64, writable=True)])
    cluster = factory(driver, layout, [dict(address=0x01000000, bytes=64, allocated_bytes=64)])
    try:
        for epoch in (0, 1):
            for endpoint in (0, 128, 1, 129, 2, 130, 3, 131):
                data = struct.pack("<2s4BHII", b"SA", 0, 1, 1, endpoint, 1, epoch, 0) + bytes([3-epoch]) + bytes(31)
                reply = cluster.frame(data + struct.pack("<I", zlib.crc32(data)))
                assert len(reply) == 52 and reply[4:6] == bytes([0x81, endpoint])
                assert zlib.crc32(reply[:-4]) == int.from_bytes(reply[-4:], "little")
        assert cluster.idle()
        return dict(kind="feedback-isolation-test", endpoints=8, stats=cluster.stats())
    finally:
        cluster.close()
