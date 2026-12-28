"""Original HAL addresses in Unicorn and an isolated AN500 exception cross-check."""
import argparse
from copy import deepcopy
import resource
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_chain19 as chain
import irq19_audit as audit_irq
import irq19_map as mapping
from irq19_map import digest, ensure
from test_m7 import QEMU_SHA256
from test_chain19 import auto, hand, layout, require, segment, vf

GUESTS = [HERE/("irq19_guest."+ext) for ext in ("c", "S", "ld")]
GCC = ["arm-none-eabi-gcc", "-mcpu=cortex-m7", "-mthumb", "-mfpu=fpv5-d16", "-mfloat-abi=hard",
       "-mgeneral-regs-only", "-Os", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-nostdlib", "-std=c11", "-I."]
SCOPE = dict(kind="siant-irq19-cross-check", hardware_verified=False, deployable=False, synthetic=True,
             boot="auto19_unicorn_direct_irq", exceptions="qemu_mps2_an500_relocated_handlers",
             physical_protocol=False, worst_case_bytes=None, qemu_sha256=QEMU_SHA256)
# Named inputs and tested GCC/ld are part of this experiment. Reordering or
# rebuilding the guest requires a new review before any CPU execution.
GUEST_PIN = {
    0: {0: "ce4b81651e0f0e265c554279aea58168cd6a045c569106bc65d9040900cde0dc",
        18: "a662a747659e54d68d59b9a9e803476dcd24d711b586bbceffca367490e14432",
        19: "9bd8779cbdfbc6bd375a084e2e4e8c3a9958e03cf564c77baa9cf9446f8a12a8"},
    2: {0: "80e8a7b35c6ccc82b063e39904e02cf6190ef85b025a8b94c0865818911b5316",
        18: "178be58f820ea9887720d290d512f86ad800df982be0dcc4ea9a69a38bb8d671",
        19: "218f604ca1cdd3cfb6e83fe9cef613bf5620a59f333ef7cde762c7c613318b62"}}
CAPTURE = HERE/"irq19_capture.py"


def capture(work, rx, args, prior, old, loc):
    require(prior["elf_sha256"] == vf.IMAGES[rx], "wrong legacy reference")
    image, audit, elf = layout.build(work, rx, old, prior, loc)
    require(image["sha256"] == auto.IMAGES[rx], "different reset image")
    src = loc/"snap"
    src.mkdir()
    for name in vf.FIXTURES:
        if name not in ("port.json", "port.elf", "peer.so"):
            shutil.copyfile(old/name, src/name)
    shutil.copyfile(elf, src/"port.elf")
    (src/"port.json").write_bytes(segment.encoded(image))
    (src/"config.json").write_bytes(segment.encoded(dict(model="tiny-dense")))
    for name in ("handoff19_model.py", "feedback_hal19_entry.py", "native_uart.py", "limit19_model.py",
                 "vector_feedback_model.py", "auto19_model.py"):
        shutil.copyfile(HERE/name, src/name)
    shutil.copyfile(HERE.parent/"m7/stack_model.py", src/"stack_model.py")
    shutil.copyfile(segment.h.fb.CONTROLLER, src/"firmware_feedback.py")
    files = segment.frozen(src)
    require(files["port.elf"] == image["sha256"], "capture image mismatch")
    result = segment.assets.read_json(hand.run_isolated(args.wheel, src, CAPTURE, capture=True))
    require(files == segment.frozen(src), "changed capture files")
    auto.check_boot(result["boot"], image, rx, [0, 0, 1, 2, 3], 8)
    return image, audit, elf, files, result


def symbols(folder, elf):
    result = {}
    for line in chain.port.run(folder, "arm-none-eabi-nm", "-P", "-S", "--defined-only", elf).splitlines():
        name, kind, value, *_ = line.split()
        if name in result:
            ensure(name.startswith(("__","$")) or kind.islower(), "duplicate external symbol")
        result[name] = int(value, 16)
    return result


def sections(elf):
    raw = elf.read_bytes()
    ensure(raw[:6] == b"\x7fELF\x01\x01" and struct.unpack_from("<HH", raw, 16) == (2, 40),
           "expected little-endian ARM executable")
    sh, = struct.unpack_from("<I", raw, 32)
    step, count, index = struct.unpack_from("<HHH", raw, 46)
    ensure(step == 40 and 0 < index < count <= 32, "wrong section table")
    offset, = struct.unpack_from("<I", raw, sh+index*step+16)
    result = {}
    for i in range(count):
        key, typ, flags, at, start, size = struct.unpack_from("<6I", raw, sh+i*step)
        if flags & 2:
            name = raw[offset+key:].split(b"\0", 1)[0].decode("ascii")
            ensure(name not in result and (typ == 1 or (name == ".bss" and typ == 8)), "unexpected section")
            result[name] = (at, raw[start:start+size] if typ == 1 else b"")
    ensure(set(result) == {".vectors", ".measured", ".snapshot", ".text", ".bss"}, "extra load region")
    return result


def verify_guest(loaded, names, rx, origin, sparse, samples):
    vectors = [0]*64
    vectors[:2] = [0x20400000, names["start"] | 1]
    vectors[2:7] = [names["trap"] | 1]*5
    for i, v in zip([15, 27+rx, 28, 55], origin):
        vectors[i] = v-mapping.FLASH
    vectors[47] = vectors[55]
    ensure(loaded[".vectors"] == (0, struct.pack("<64I", *vectors)), "guest vector mismatch")
    ensure(loaded[".measured"] == (1024, sparse), "unexpected opcode or relocation")
    address, state = loaded[".snapshot"]
    pad = names["samples"]-address
    ensure(loaded[".text"][0] == 0x10000 and loaded[".bss"][0] == 0x20200000 and
           0 <= pad < 4 and state == b"\0"*pad+samples, "guest staged data mismatch")
    return vectors


def limit_log():
    resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))


def launch(folder, root, mode):
    cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib", "--ro-bind", "/lib64", "/lib64",
           "--ro-bind", root, "/qemu", "--ro-bind", folder / "lab.elf", "/lab.elf",
           "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--chdir", "/tmp", "--setenv", "HOME", "/tmp",
           "--setenv", "LD_LIBRARY_PATH", "/qemu/usr/lib/x86_64-linux-gnu:/qemu/lib/x86_64-linux-gnu",
           "/qemu/usr/bin/qemu-system-arm", "-M", "mps2-an500", "-cpu", "cortex-m7", "-nodefaults",
           "-no-user-config", "-nic", "none", "-monitor", "none", "-serial", "none", "-display", "none",
           "-semihosting-config", "enable=on,target=native", "-d", "int,exec,nochain,guest_errors",
           "-dfilter", "0x400+0xa1e0", "-singlestep", "-kernel", "/lab.elf"]
    with TemporaryFile(dir=folder) as out:
        child = subprocess.run(cmd, cwd=folder, stdout=out, stderr=subprocess.STDOUT, timeout=15,
                               stdin=subprocess.DEVNULL, preexec_fn=limit_log)
        out.seek(0)
        log = out.read().decode("ascii")
    ensure(child.returncode == (7 if mode else 0), f"unexpected MPS2 exit {child.returncode} "+log[-240:])
    return log


def compile_guest(folder, rx, source, mapping_inputs, mode):
    sparse, samples, config, _ = mapping_inputs
    (folder/"measured").write_bytes(sparse)
    (folder/"samples").write_bytes(samples)
    (folder/"config.h").write_bytes(config)
    # Named objects avoid gcc-generated temporary filenames in the ELF.
    for src, name in zip(GUESTS, ["guest.o", "dispatch.o"]):
        chain.port.run(folder, *GCC, f"-DFAULT={mode}", "-c", src, "-o", name)
    elf = folder/"lab.elf"
    chain.port.run(folder, *GCC, "-Wl,--build-id=none", "-T", GUESTS[2], "guest.o", "dispatch.o", "-o", elf)
    names = symbols(folder, elf)
    loaded = sections(elf)
    vectors = verify_guest(loaded, names, rx, source["vectors"], sparse, samples)
    return dict(elf_sha256=digest(elf.read_bytes()), vectors=vectors, symbols=names, config_sha256=digest(config)), loaded


def rejections(rx, data, loaded, guests, inputs):
    """Mutate copies outside either guest. Each must fail the intended check."""
    denied = []
    guest = guests[0]

    def expect(label, reason, check):
        try:
            check()
        except ValueError as exc:
            ensure(str(exc) == reason, "unexpected rejection "+label+": "+str(exc))
            denied.append(label)
        else:
            raise ValueError("accepted mutation "+label)

    for label, part, index, reason in (
            ("unlisted_vector", ".vectors", 4*(29-rx), "guest vector mismatch"),
            ("wrong_alias", ".vectors", 4*47, "guest vector mismatch"),
            ("handler_opcode", ".measured", 0x6fe-1024, "unexpected opcode or relocation"),
            ("literal_offset", ".measured", 0x1af0-1024, "unexpected opcode or relocation"),
            ("unexpected_handler", ".measured", 0, "unexpected opcode or relocation"),
            ("state_changed", ".snapshot", -1, "guest staged data mismatch")):
        addr, raw = loaded[part]
        altered = bytearray(raw)
        altered[index] ^= 1
        mutant = dict(loaded)
        mutant[part] = addr, bytes(altered)
        expect(label, reason, lambda: verify_guest(mutant, guest["symbols"], rx, data["vectors"], *inputs[:2]))
    for label, at in (("callback", 0xec), ("stream_address", 0xb0)):
        pre = deepcopy(data["events"]["pair"])
        mem = bytearray.fromhex(pre["before"][0])
        mem[at] ^= 4
        pre["before"][0] = mem.hex()
        expect(label, "unexpected handle or DMA callback", lambda: mapping.relocate_words("pair", rx, pre))
    for label, key, tag, at, reason in (
            ("wrong_vtor", "tick", "V", 0, "changed VTOR or dynamic vector"),
            ("masked_priority", "masked", "P", 3, "wrong pending or enabled set"),
            ("wrong_pended_dma", "pair", "P", 0, "wrong pending or enabled set"),
            ("disabled_delivery", "disabled", "R", 0, "wrong IRQ result"),
            ("changed_exec", "rx", "fetch", 1, "unexpected executed instruction or selection"),
            ("inverted_order", "pair", "vectors", 0, "exception sequence or EXC_RETURN"),
            ("wrong_xpsr", "misalign", "M", -2, "stacked xPSR, SP, FP or return PC"),
            ("wrong_pc", "rx", "M", -2, "stacked xPSR, SP, FP or return PC"),
            ("lost_fp", "eager", "M", -4, "stacked xPSR, SP, FP or return PC"),
            ("lazy_write", "lazy", "M", -4, "stacked xPSR, SP, FP or return PC"),
            ("nested_return", "nested_fp", "N", 5, "wrong interruption of SysTick"),
            ("restored_sp", "tx", "A", -1, "restored registers or SP"),
            ("stale_callback", "tx_error", "C", -1, "RAM/DMA/USART delta"),
            ("masked_spill", "spill", "R", 6, "wrong IRQ result"),
            ("wrong_fault", "bad_stack", "F", 3, "unexpected fault evidence")):
        owner, = [g for g in guests if key in g["records"]]
        case = deepcopy(owner["records"][key])
        (case if tag in case else case["fields"])[tag][at] ^= 1
        expect(label, reason, lambda: audit_irq.verify(audit_irq.CASES.index(key), rx, data["events"],
                                                        owner["symbols"], case))
    return denied


def collect(args, work, stages):
    stages.append("vendor")
    env, peer = chain.environment(args, work)
    proofs, rows = [], []
    for rx in (0, 2):
        stages.append(f"original_rx{rx}")
        source, = [p for p in env["linux"]["projects"] if p["rx"] == rx]
        old, prior = chain.reopen(work, rx, source, args.suite, peer)
        with TemporaryDirectory(dir=work) as tmp:
            loc = Path(tmp)
            image, audit, elf, files, data = capture(work, rx, args, prior, old, loc)
            stages.append(f"relocate_rx{rx}")
            asm = chain.port.run(loc, "arm-none-eabi-objdump", "-d", elf)
            inputs = mapping.prepare(rx, elf.read_bytes(), image, data, asm, symbols(loc, elf))
            proof = dict(rx=rx, elf_sha256=image["sha256"], **chain.linked(image, audit, prior),
                         fixtures=files, capture=data, relocations=inputs[3], qemu=[])
            outcomes = {}
            for mode in (0, 18, 19):
                stages.append(f"an500_rx{rx}_{mode}")
                lab = loc/f"an500-{mode}"
                lab.mkdir()
                guest, loaded = compile_guest(lab, rx, data, inputs, mode)
                ensure(guest["elf_sha256"] == GUEST_PIN[rx][mode], "unexpected AN500 executable")
                if mode == 0:
                    normal = loaded
                log = launch(lab, args.qemu_root, mode)
                ensure(digest((lab/"lab.elf").read_bytes()) == guest["elf_sha256"], "guest changed")
                rec = audit_irq.decode(log, rx, mode)
                for key, case in rec["records"].items():
                    outcomes[key] = audit_irq.verify(audit_irq.CASES.index(key), rx, data["events"],
                                                     guest["symbols"], case)
                proof["qemu"].append(dict(guest, mode=mode, **rec))
            stages.append(f"mutations_rx{rx}")
            proof["mutations"] = rejections(rx, data, normal, proof["qemu"], inputs)
            for key in audit_irq.EVENTS:
                direct = data["events"][key]
                ensure(outcomes[key]["handler"] == direct["sp"]-direct["handler_low"], "different handler depth")
            proofs.append(proof)
            rows.append(dict(rx=rx, elf_sha256=image["sha256"], guests=[g["elf_sha256"] for g in proof["qemu"]],
                             manual=data["irq"], denied=len(proof["mutations"]), direct_fault_vectors=[r["vector"] for r in data["direct_only"]],
                             handlers_sha256=inputs[3]["sparse_sha256"], cases=outcomes))
    sources = chain.sources(Path(__file__).resolve(), *GUESTS, CAPTURE, Path(mapping.__file__), Path(audit_irq.__file__))
    evidence = segment.encoded(dict(SCOPE, **env, sources=sources, gcc=GCC, results=proofs))
    summary = segment.encoded(dict(SCOPE, ok=True, results=rows, evidence_sha256=digest(evidence)))
    return {"summary.json": summary, "evidence.json": evidence}


def main(stages):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("st-root", "suite", "wheel", "qemu-root"):
        p.add_argument("--"+name, type=Path, required=True)
    target = p.add_mutually_exclusive_group()
    target.add_argument("--output", type=Path)
    target.add_argument("--verify", type=Path)
    args = p.parse_args()
    args.st_root = args.st_root.resolve(strict=True)
    args.suite = hand.direct_folder(args.suite)
    args.qemu_root = hand.direct_folder(args.qemu_root)
    ensure(args.suite.is_dir() and args.wheel.name == hand.WHEEL and
           digest(hand.read_file(args.wheel, 16 << 20)) == hand.DIGEST, "missing suite or wrong wheel")
    ensure(digest(hand.read_file(args.qemu_root/"usr/bin/qemu-system-arm", 64 << 20)) == QEMU_SHA256,
           "wrong QEMU")
    if args.output:
        args.output = hand.direct_folder(args.output)
        ensure(not args.output.exists() and not any(args.output.is_relative_to(x) for x in
               (args.st_root, args.suite, args.qemu_root)), "expected new output")
    if args.verify:
        args.verify = hand.direct_folder(args.verify)
        ensure({p.name for p in args.verify.iterdir()} == {"evidence.json", "summary.json"}, "unexpected files")
    with TemporaryDirectory(prefix="irq-lab-") as tmp:
        files = collect(args, Path(tmp), stages)
    if args.output:
        stages.append("publish")
        with hand.publish(args.output) as out:
            for name, data in files.items():
                (out/name).write_bytes(data)
    if args.verify:
        stages.append("rebuild")
        for name, data in files.items():
            ensure(hand.read_file(args.verify/name, 4 << 20) == data, "rebuild differs at "+name)
    print(files["summary.json"].decode(), end="")


if __name__ == "__main__":
    chain.cli(SCOPE, main)
