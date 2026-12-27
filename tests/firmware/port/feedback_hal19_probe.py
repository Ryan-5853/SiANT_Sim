"""Non-generative four-node HAL19 test. No engine or collected answers are staged."""
import struct
import zlib

from fw_replay import require


def execute(engine, image, config, driver, factory):
    require(not engine.exists() and image is None and config["model"] == "tiny-dense", "unexpected probe input")
    sizes = (32, 63, 4096, 4160)
    stride, address = 4160, 0x01000040
    layout = dict(nodes=4, windows=8, window_bytes=65536, axi_bytes=262144, dtcm_bytes=98304,
                  ddr_bytes=8*stride, objects=[dict(offset=j*stride, bytes=sizes[j % 4], writable=j >= 4)
                                              for j in range(8)])
    data = [bytes((31*j+47*i+1) % 256 for j in range(n)) for i, n in enumerate(sizes)]
    cluster = factory(driver, layout, [dict(address=address, bytes=stride, allocated_bytes=stride)])

    def issue(ep, seq, op, *args, epoch=1, code=0):
        request = struct.pack("<2s4BHII", b"SA", 0, 1, 1, ep, 1, epoch, seq)
        request += struct.pack("<4B7I", op, 0, 0, 0, *args, *([0]*(7-len(args))))
        reply = cluster.frame(request + struct.pack("<I", zlib.crc32(request)))
        a, b = ((8, 65536) if ep >= 128 else (262144, 98304)) if op == 3 else (0, 0)
        expected = struct.pack("<2s4BHII", b"SA", 0, 1, 255 if code else 129, ep, 1, epoch, seq)
        expected += struct.pack("<HH7I", code, 0 if code else 65535, int(not code), 0, 0, 0, 0, a, b)
        require(reply == expected + struct.pack("<I", zlib.crc32(expected)),
                f"wrong response at endpoint {ep}, seq {seq}, op {op}: {reply.hex()}")

    try:
        for epoch in (0, 1):
            for ep in (0, 128, 1, 129, 2, 130, 3, 131):
                issue(ep, 0, 3-epoch, epoch=epoch)
        for i, payload in enumerate(data):
            cluster.seed(i*stride, payload)
        # Use the same local address for different bytes on four CPUs.
        # No STORE is allowed until all four LOADs have finished.
        for i, n in enumerate(sizes):
            issue(128+i, 1, 0x80, 2*i, 1, i*stride, 0, n)
            issue(i, 1, 0x10, address, 2*i, 1, n)
        for i, n in enumerate(sizes):
            issue(128+i, 2, 0x81, 2*i+1, 1, n)
            issue(i, 2, 0x11, address, 2*i+1, 1, n)
        for i, n in enumerate(sizes):
            issue(128+i, 3, 0x82, 2*i+1, 1, (4+i)*stride, 0, n)
        for i, payload in enumerate(data):
            require(cluster.observe((4+i)*stride, len(payload)) == payload, f"cross-node alias {i}")
        positive = cluster.stats()
        # A fresh, otherwise valid lease belongs to node 0. Node 1 must not
        # cause a DMA, acquire it, or publish data when it submits a LOAD.
        issue(128, 4, 0x80, 0, 2, 0, 0, sizes[0])
        before = [m.mdma_digest.digest() for m in cluster.mcus]
        issue(1, 3, 0x10, address, 0, 2, sizes[0], code=11)
        require(cluster.lease is None and not cluster.mcus[1].active and
                before == [m.mdma_digest.digest() for m in cluster.mcus], "foreign grant started a DMA")
        return dict(positive=positive, rejected_foreign_lease=True, checked_bytes=sum(sizes))
    finally:
        cluster.close()
