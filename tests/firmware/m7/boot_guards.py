"""Force selected fail-stop conditions inside a Cortex-M7 model only."""
import json
import sys

sys.path.insert(0, "/")
from boot_model import Board, AXI, DTCM, UART, UC_HOOK_CODE, check_double
from unicorn.arm_const import UC_ARM_REG_IPSR, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_PRIMASK


def observed(board, case):
    stage, fault, test, count, errors = board.words()[2:]
    assert board.m.reg_read(UC_ARM_REG_PRIMASK) == 1
    return dict(case=case, stage=stage, diagnostic=fault, self_test=test, executions=count,
                link_errors=errors, tx_replies=board.frames)


def startup(name, crc):
    b = Board(name)
    injected = []

    def corrupt(cpu, pc, size, _user):
        assert not injected
        if crc:
            # Change only the CPU's source pointer. The reference bytes in
            # Flash and all instructions remain the original trusted image.
            ptr = cpu.reg_read(UC_ARM_REG_R0)
            assert bytes(cpu.mem_read(ptr, 9)) == b"123456789" and cpu.reg_read(UC_ARM_REG_R1) == 9
            assert not any(cpu.mem_read(AXI, 9))
            cpu.reg_write(UC_ARM_REG_R0, AXI)
        else:
            # Corrupt a RAM copy after startup copied .data and before main checks it.
            section = b.spec["sections"][".data"]
            data = bytes(cpu.mem_read(section["base"], section["bytes"]))
            marker = (0x5aa55aa5).to_bytes(4, "little")
            assert data.count(marker) == 1
            b.put(section["base"] + data.index(marker), 0)
        injected.append(pc)

    address = b.sym["fw_crc32" if crc else "main"] & ~1
    b.m.hook_add(UC_HOOK_CODE, corrupt, begin=address, end=address)
    b.expect_fault(b.entry, 14)
    assert injected == [address]
    assert b.words()[2:] == (1, 14, 0, 0, 0)
    assert not b.get(UART) and not b.get(b.stream(b.rx)) and not b.get(b.stream(b.tx))
    return observed(b, "crc_input" if crc else "data_copy")


def busy(name):
    b = Board(name)
    b.boot()
    reset, fill, copy = b.spec["vectors"]["samples"]
    for case in (reset, fill):
        assert b.exchange(bytes.fromhex(case["request"])).hex() == case["response"]
    assert not any(b.m.mem_read(DTCM, 32))
    # A pending TX belongs to another in-flight transfer. Do not let the
    # firmware overwrite it, even though the next COPY has already executed.
    tx = b.stream(b.tx)
    marker = b"\x39" * b.tx["bytes"]
    b.m.mem_write(b.tx["address"], marker)
    b.put(tx + 4, 17)
    b.put(tx, b.get(tx) | 1)
    b.feed(bytes.fromhex(copy["request"]))
    b.expect_fault(b.pc(), 12)
    assert b.words()[2:] == (3, 12, 3 if b.spec["selftest"] else 1, 2, 0)
    assert b.get(tx) & 1 and b.get(tx + 4) == 17
    assert bytes(b.m.mem_read(b.tx["address"], len(marker))) == marker
    assert bytes(b.m.mem_read(DTCM, 32)) == b"\xa5" * 32
    return dict(observed(b, "busy_tx"), copy_executed=True, previous_tx_unchanged=True)


def unhandled(name):
    # Invoke the real vector as a subroutine. IPSR is supplied explicitly,
    # without modeling NVIC preemption or claiming automatic exception stacking.
    b = Board(name)
    b.boot()
    vector = 16
    assert b.vectors[vector] == b.sym["Default_Handler"] | 1
    b.m.reg_write(UC_ARM_REG_IPSR, vector)
    assert b.m.reg_read(UC_ARM_REG_IPSR) == vector
    b.expect_fault(b.vectors[vector], 0x10000 | vector)
    return dict(observed(b, "unexpected_vector"), injected_ipsr=vector)


if __name__ == "__main__":
    check_double()
    runs = []
    for image in ("command", "loop"):
        board = Board(image)
        runs.append(dict(name=image, image_sha256=board.spec["sha256"], cpu_model=board.m.ctl_get_cpu_model(),
                         cases=[startup(image, False), startup(image, True), busy(image), unhandled(image)]))
    print(json.dumps(dict(scope="synthetic_mmio", hardware_verified=False, deployable=False, runs=runs)))
