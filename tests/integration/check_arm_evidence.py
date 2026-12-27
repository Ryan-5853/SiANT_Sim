"""Corrupt individual ARM and serial counters without needing ST sources, weights or an emulator."""
import hashlib
import json
from pathlib import Path
import tempfile

from check_arm_replay import byte_counts, check_reference, compare
from siant_image import require


def rejects(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("corrupted evidence was accepted")


def frame(node, records):
    return (b"SA\0\1\1"+bytes([node])+records.to_bytes(2, "little")+bytes(12+32*records)).hex()


def main():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/"tape.jsonl"

        def count(commands):
            path.write_text("".join(json.dumps(dict(command=x))+"\n" for x in commands), encoding="ascii")
            return byte_counts(path)

        counts = count(["W payload", "R payload", frame(128, 1)]+[frame(0, 16)]*4+
                       [frame(1, 1)]*3+[frame(2, 2)]*3+[frame(3, 1)]*2)
        require(counts == dict(received=2640, by_node=[2128, 156, 252, 104], replies=12, wraps=1),
                "traffic or per-node wrap accounting")
        require(count([frame(i, 16) for i in range(4)])["wraps"] == 0, "wraps must not cross nodes")
        for malformed in ("00", frame(0, 0), frame(4, 1), frame(0, 17), frame(0, 1)[:-2],
                          "ffff"+frame(1, 1)[4:]):
            rejects(count, [malformed])

        chunks = [bytes([n]) for n in (17, 43)]
        digests = [hashlib.sha256(b*588288).hexdigest() for b in chunks]
        ref = dict(positions=[dict(position=i, token=t, bytes=588288, top1=0, sha256=digests[i])
                              for i, t in enumerate((504, 3575))],
                   reference="siant-numpy-ordered-binary32-v1", hardware_verified=False,
                   image_sha256="a"*64, checkpoints_sha256="b"*64, precision="f32")
        real = dict(positions=2, image_sha256="a"*64, checkpoints_sha256="b"*64, precision="f32")
        check_reference(real, ref)
        for key, value in (("positions", 1), ("positions", True), ("checkpoints_sha256", "a"*64),
                           ("image_sha256", "b"*64), ("precision", "w8a8")):
            rejects(check_reference, dict(real, **{key: value}), ref)
        rejects(check_reference, real, dict(ref, positions=ref["positions"][::-1]))
        widths = ([2304]*2+[256]*6+[2304]*3)*30+[65536]*3
        require(len(widths) == 333 and sum(widths) == 588288, "prefix widths")
        tape = ["".join(json.dumps(dict(command=f"R 0 {n}", expected=(c*n).hex()))+"\n"
                        for n in widths) for c in chunks]
        path.write_text(tape[0]+tape[1])
        require(byte_counts(path, ref)["received"] == 0, "checkpoints are not serial frames")
        for corrupt in (tape[1]+tape[0], tape[0], tape[0]+tape[1]+tape[0]):
            path.write_text(corrupt)
            rejects(byte_counts, path, ref)

    info = dict(firmware="test_only", callbacks="foreground", hardware_verified=False, deployable=False,
                physical_protocol=None, uart_rx_stream=None, drivers=dict(ospi="a"*64, mdma="b"*64),
                sdk_sha256="c"*64, elf_sha256="d"*64)
    c = dict(hardware_verified=False, ok=True, dma_commits=1, dma_segments=2, load_bytes=24, store_bytes=4,
             workload_by_endpoint={str(i): 1 for i in range(4)}, replies_sha256="e"*64)
    result = dict(c, cpu_model=10, cpu="cortex-m7", mmio="synthetic", control="host_c", deployable=False,
                  transport_sha256="f"*64, arm_frames=12, arm_workload_batches=4, arm_probes=3,
                  arm_segments=2, arm_commits=1, arm_read_bytes=24, arm_write_bytes=4)
    compare(info, result, c, None, counts)
    rejects(compare, info, dict(result, uart_wraps=0), c, None, counts)
    for rx in (0, 2):
        image = dict(info, uart_rx_stream=rx)
        serial = dict(result, console="native_usart3", uart_rx_stream=rx, uart_resource_sha256="0"*64,
                      uart_received=2640, uart_wraps=1, uart_replies=12)
        compare(image, serial, c, rx, counts)
        for probes in (1, 2, 4, 3.0):
            rejects(compare, image, dict(serial, arm_probes=probes), c, rx, counts)
        for key, value in dict(uart_rx_stream=False, drivers={"ospi": "a"*64}, physical_protocol="available",
                               hardware_verified=True, callbacks="irq", deployable=True, elf_sha256="bad").items():
            rejects(compare, dict(image, **{key: value}), serial, c, rx, counts)
        for key, value in dict(cpu_model=11, cpu="cortex-m33", mmio="device", control="arm", arm_read_bytes=25,
                               arm_write_bytes=0, arm_commits=True, arm_probes=0, arm_segments=1, arm_frames=11,
                               arm_workload_batches=12, console="direct", uart_rx_stream=False, uart_wraps=True,
                               uart_received=2650, uart_replies=10, uart_resource_sha256="bad", deployable=True,
                               replies_sha256="a"*64, transport_sha256="x"*64, hardware_verified=0).items():
            rejects(compare, image, dict(serial, **{key: value}), c, rx, counts)
    print("ARM replay evidence rejects inconsistent CPU, UART, DMA, responses and traffic")


if __name__ == "__main__":
    main()
