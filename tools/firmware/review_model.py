"""Run inside test_boot.run_isolated. The only input is a reconstructed CPU fixture."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, "/")
from boot_model import Board, END, FLASH, check_double


class ReviewBoard(Board):
    def run(self, start, stop, limit=3000000):
        # Large FILL/COPY batches can exceed the default instruction count.
        # Keep the per-exchange time limit and the outer process timeout.
        super().run(start, stop, 0 if stop == self.sym["board_send"] else limit)

    def startup(self):
        self.boot()
        magic, node, stage, fault, test, executions, errors = self.words()
        loop = None
        if self.spec["selftest"]:
            loop = struct.unpack("<8I", self.m.mem_read(self.diagnostic + 96, 32))
        return dict(magic=magic, node_id=node, stage=stage, fault=fault, self_test=test,
                    executions=executions, link_errors=errors, ram_loop=loop,
                    running_build=bytes(self.m.mem_read(self.diagnostic + 28, 64)).decode("ascii"))

    def snapshot(self):
        pools = {}
        for name, p in self.resource["memory"]["pools"].items():
            data = self.m.mem_read(p["physical_base"], p["bytes"])
            pools[name] = dict(first32=bytes(data[:32]).hex(), sha256=sha256(data).hexdigest())
        return pools

    def inspect(self, requests):
        startup = self.startup()
        initial = self.words()[:5]
        steps = []
        for item in requests:
            data = bytes.fromhex(item["command"])
            if item["drop"]:
                # Only the built-in bad CRC reaches here. Verify no DMA TX,
                # then the immediately following good frame must still pass.
                self.feed(data)
                self.run(self.pc(), END, 80000)
                assert not self.get(self.stream(self.tx)) & 1
                reply = "-"
            else:
                reply = self.exchange(data).hex()
            words = self.words()
            assert words[:5] == initial
            steps.append(dict(label=item["label"], command=item["command"], response=reply,
                              executions=words[5], link_errors=words[6], pools=self.snapshot()))
        valid = self.spec["sections"][".valid"]
        size = Path("/fixtures/node.bin").stat().st_size
        return dict(cpu_model=self.m.ctl_get_cpu_model(), diagnostic_address=self.diagnostic,
                    startup=startup, steps=steps, pools=self.snapshot(),
                    model_flash_sha256=sha256(self.m.mem_read(FLASH, size)).hexdigest(),
                    validity_cleared=not any(self.m.mem_read(valid["base"], valid["bytes"])))


if __name__ == "__main__":
    check_double()
    requests = json.loads(Path("/fixtures/requests.json").read_bytes())
    print(json.dumps({name: ReviewBoard("node").inspect(steps) for name, steps in requests.items()}))
