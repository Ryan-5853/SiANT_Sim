"""Inside bwrap. Two real bus callback paths, identical command and fault probes."""
import struct

from fw_replay import require
from boot_model import make_m7, FLASH
from unicorn import (UcError, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                     UC_ERR_READ_UNMAPPED, UC_ERR_WRITE_UNMAPPED)
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1
from resume_wire import CELL, Wire, packet
from steady_mmio import observed, PeripheralBus, PAGES


def access(bus, opcode, address, value=0):
    bus.mem_write(FLASH, bytes.fromhex(opcode))
    bus.ctl_remove_cache(FLASH, FLASH+2)
    bus.reg_write(UC_ARM_REG_R0, value)
    bus.reg_write(UC_ARM_REG_R1, address)
    bus.emu_start(FLASH | 1, FLASH+2, timeout=500000, count=2)
    return bus.reg_read(UC_ARM_REG_R0)


def boundaries(pages):
    # Thumb STRB/STRH/STR and LDRB/LDRH/LDR [r1]. Test legal byte,
    # halfword and word accesses at the end of the 4 KiB OSPI page.
    bus = PeripheralBus(make_m7(), pages)
    for base in sorted(PAGES):
        bus.mem_map(base, 4096)
    base, limit = 0x52005000, 0x52006000
    seen = []
    hook = bus.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                        lambda _, kind, addr, size, value, __: seen.append((kind, addr, size)),
                        begin=base, end=limit-1)
    for n, write, read in [(1, "0870", "0878"), (2, "0880", "0888"), (4, "0860", "0868")]:
        address = limit-n
        access(bus, write, address, 0x5a371429)
        require(access(bus, read, address) == 0x5a371429 % (1 << (8*n)), "wrong access width")
    require([k[2] for k in seen] == [1, 1, 2, 2, 4, 4], "width callbacks omitted")
    bus.hook_del(hook)
    access(bus, "0868", limit-4)
    require(len(seen) == 6, "removed callback still ran")
    faults = []
    for operation, wanted in (("0868", UC_ERR_READ_UNMAPPED), ("0860", UC_ERR_WRITE_UNMAPPED)):
        try:
            access(bus, operation, limit)
        except UcError as exc:
            require(exc.errno == wanted, "unexpected MMIO failure")
            faults.append(exc.errno)
        else:
            raise ValueError("one-past-end accepted")
    evidence = bus.evidence()

    def forbidden(*_):
        raise ValueError("injected MMIO failure")

    bus.hook_add(UC_HOOK_MEM_READ, forbidden, begin=base+80, end=base+83)
    try:
        access(bus, "0868", base+80)
    except ValueError as exc:
        require(str(exc) == "injected MMIO failure", "wrong exception")
    else:
        raise ValueError("dropped MMIO exception")
    return dict(bus=evidence, events=seen, rejected=faults, exception_propagated=True)


def exercise(driver, factory, mode):
    size = 65536
    local = 0x01000000
    layout = dict(nodes=4, windows=8, window_bytes=size, axi_bytes=262144, dtcm_bytes=98304,
                  ddr_bytes=8*size, objects=[dict(offset=j*size, bytes=size, writable=j >= 4)
                                            for j in range(8)])
    with observed(mode):
        peer = factory(driver, layout, [dict(address=local, bytes=size, allocated_bytes=size)])
    try:
        wire = Wire(peer)
        wire.startup()
        payloads = [bytes((i*33+j*7+1) % 256 for j in range(size)) for i in range(4)]
        for i, payload in enumerate(payloads):
            peer.seed(i*size, payload)

        def send(ep, op, *args):
            cmd = CELL.pack(op, 0, 0, 0, *args, *([0]*(7-len(args))))
            wire.send(packet(ep, 1, wire.seq[ep]+1, cmd))

        for i in range(4):
            send(i+128, 128, i, 1, i*size, 0, size)
            send(i, 16, local, i, 1, size)
        for i in range(4):
            send(i+128, 129, i+4, 1, size)
            send(i, 17, local, i+4, 1, size)
            send(i+128, 130, i+4, 1, (i+4)*size, 0, size)
        for i, payload in enumerate(payloads):
            require(peer.observe((i+4)*size, size) == payload, f"window {i+4} readback")
        # Cross the RX ring boundary with valid, duplicate sequence frames.
        for idx in range(4):
            send(idx, 19, local, 32, idx)
            cmd = CELL.pack(19, 0, 0, 0, local, 32, idx, 0, 0, 0, 0)
            duplicate = packet(idx, 1, 3, cmd)
            ack = packet(idx, 1, 3, struct.pack("<HH7I", 0, 65535, 1, 0, 0, 0, 0, 0, 0), 129)
            for _ in range(38):
                require(peer.frame(duplicate) == ack, "wrong cached response")
        stats = peer.stats()
        require(stats["uart_wraps"] == 4 and stats["dma_segments"] == 128 and stats["dma_commits"] == 8
                and stats["load_bytes"] == stats["store_bytes"] == 4*size, "window coverage")
        errors, rollovers, traces = [], [], []
        for instance in peer.mcus:
            board = instance.serial
            board.put(board.sym["milliseconds"], 0xfffffffe)
            board.tick(3)
            require(board.get(board.sym["milliseconds"]) == 1, "HAL tick did not wrap")
            rollovers.append(board.get(board.sym["milliseconds"]))
            traces.append(instance.m.evidence())
            # No lease exists. The actual command callback must reject either
            # a data register read or an instruction write out of sequence.
            code, offset = ("0868", 0x50) if instance.node % 2 else ("0860", 0x110)
            try:
                access(instance.m, code, 0x52005000+offset, 0x5aa5)
            except ValueError as exc:
                require("without a model lease" in str(exc), "unrelated OSPI fault")
                errors.append(str(exc))
            else:
                raise ValueError("unleased MMIO accepted")
        return dict(stats=stats, rollovers=rollovers, faults=errors, traces=traces)
    finally:
        peer.close()


def execute(engine, image, config, driver, factory):
    require(not engine.exists() and image is None, "unexpected model data")
    require(boundaries(False) == boundaries(True), "MMIO access or error handling mismatch")
    original = exercise(driver, factory, "audit")
    paged = exercise(driver, factory, "pages")
    require(original == paged, "page path altered CPU results or peripheral accesses")
    return paged
