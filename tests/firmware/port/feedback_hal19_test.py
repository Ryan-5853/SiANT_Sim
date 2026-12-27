"""Check both HAL routes without relying on a live generation engine or external weights."""
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import feedback_hal19 as h


def check(work, suite, archive, sdk, rx):
    out = work/f"ro{rx}"
    out.mkdir()
    header = h._fixture(work, suite, archive, sdk, rx, out)
    cfg = h.fb._settings(dict(model="tiny-dense", precision="f32", schedule="paired", prompt_ids=[2, 5, 7],
                              eos_id=None, max_new_tokens=3, image_sha256=None), None, rx)
    (out/"config.json").write_text(h.fb.assets.canonical(cfg))
    shutil.copyfile(h.HERE/"feedback_hal19_probe.py", out/"firmware_feedback.py")
    result = h._isolate(out, work/"package", cfg)
    good = result["positive"]
    nodes = good["hal19"]["nodes"]
    h.require(result["rejected_foreign_lease"] and result["checked_bytes"] == 8351, "missing cross-node check")
    h.require(good["hal19"]["elf_sha256"] == header["elf_sha256"] and good["uart_rx_stream"] == rx
              and good["uart_resource_sha256"] == header["hal19"]["uart_resource_sha256"]
              and good["console"] == "hal_usart3" and good["uart_replies"] == good["arm_frames"] == 16,
              "unexpected UART profile")
    h.require([n["node_id"] for n in nodes] == [0, 1, 2, 3] and all(n["unset_node_rejected"] for n in nodes),
              "logical node assignments")
    h.require([n["segments"] for n in nodes] == [2, 2, 2, 4] and [n["commits"] for n in nodes] == [2]*4 and
              good["load_bytes"] == good["store_bytes"] == good["flush_bytes"] == 8351, "wrong segment counts")
    print(h.encode(dict(rx=rx, elf=header["elf_sha256"], frames=good["arm_frames"], bytes=good["flush_bytes"],
                        isolated_nodes=4, foreign_lease_rejected=True, hardware_verified=False, deployable=False)))
    return good["transport_sha256"], header["elf_sha256"]


def main(st, wheel, suite):
    with TemporaryDirectory(prefix="hal19-ports-") as tmp:
        work = Path(tmp)
        h.fb.extract(wheel, work/"package")
        suite = h.direct_folder(suite)
        archive = h.compare_boards(st.resolve(strict=True), suite, work, h.hal.PARAMETERS)
        sdk = h.port.library(work)
        a, b = [check(work, suite, archive, sdk, rx) for rx in (0, 2)]
        h.require(a[0] == b[0] and a[1] != b[1], "unexpected route identity or transfer difference")


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
