"""Build a relocatable command project from a closed list of repository inputs."""
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import zlib

from config import Invalid, encode, export
from verify import PROJECT_FILES, RAM_FILES, build_identity, inspect_image, digest, ImageError

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "firmware"
TEMPLATES = ("CMakeLists.txt.in", "arm-none-eabi.cmake", "startup.S.in", "h723.ld.in",
             "board.h", "board.c", "main.c", "README.md")
RUNTIME = ("command.h", "command.c", "stream.h", "stream.c")
TOOLS = ("cmake", "ninja", "arm-none-eabi-gcc", "arm-none-eabi-objcopy", "arm-none-eabi-size")


def toolchain():
    tools = {}
    for name in TOOLS:
        path = shutil.which(name)
        if not path:
            raise Invalid("TOOL", name, f"缺少离线编译工具 {name}", status=3)
        tools[name] = run([path, "--version"]).splitlines()[0]
    return tools


def run(args, *, timeout=120):
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Invalid("TOOL", str(args[0]), str(exc), status=3) from exc
    log = result.stdout + result.stderr
    if result.returncode:
        raise Invalid("BUILD", str(args[0]), log, status=3)
    return log


def sources(ram=False):
    extra = [SOURCE / ("selftest" if name.startswith("ram_loop.") else "runtime") / name
             for name in sorted(RAM_FILES)] if ram else []
    return [*extra, *(SOURCE / "runtime" / f for f in RUNTIME),
            *(SOURCE / "h723" / f for f in TEMPLATES),
            *(HERE / f for f in ("verify.py", "project.py", "h723.py", "config.py", "siant-fw"))]


def enable_ram_selftest(report):
    """Add a startup-only feature. The command receiver still has exactly six ops."""
    pools = report["resources"]["memory"]["pools"]
    if pools["axi"]["bytes"] < 96:
        raise Invalid("POOL", "firmware.axi_pool_bytes", "RAM 自检至少需要三条 32 B AXI 缓存行")
    report["capabilities"]["boot_selftest"] = "ram-loop-v1"


def identity(report):
    hashes = {p.name: digest(p) for p in sources("boot_selftest" in report["capabilities"])}
    return build_identity(hashes, report), hashes


def protect_project(destination, build_id):
    """Add a source delta when the output already holds a generated project."""
    project = destination / "project"
    manifest_path = project / "manifest.json"
    if (destination.is_symlink() or project.is_symlink() or manifest_path.is_symlink()
            or not manifest_path.is_file()):
        return
    changes = []
    try:
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        if previous["build_id"] != build_id:
            changes.append("输入摘要不同")
        known = PROJECT_FILES | RAM_FILES if previous.get("image") == "siant-selftest" else PROJECT_FILES
        for name in sorted(known):
            path = project / name
            if path.is_symlink() or not path.is_file():
                changes.append(f"缺失或已替换 {name}")
            elif digest(path) != previous["source_sha256"].get(name):
                changes.append(f"已修改 {name}")
        for name in sorted(p.name for p in project.iterdir() if p.name not in known | {"manifest.json"}):
            changes.append(f"新增 {name}")
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError):
        changes.append("原生成清单不可读")
    detail = "，".join(changes) if changes else "已有同一输入的工程"
    raise Invalid("OUTPUT_CONFLICT", "output", f"{destination} 已保留。{detail}。请指定新目录。")


def handler(dma):
    return f"DMA1_Stream{dma['stream']}_IRQHandler"


def vector_table(resources):
    # 16 core entries + external interrupt numbers 0..162. No stale handler aliases.
    entries = ["Default_Handler"] * (16 + 163)
    entries[:2] = ["_estack", "Reset_Handler"]
    for i in (7, 8, 9, 10, 13):
        entries[i] = "0"
    entries[15] = "SysTick_Handler"
    entries[16 + 39] = "USART3_IRQHandler"
    for dma in resources["dma"].values():
        entries[16 + dma["irq_number"]] = handler(dma)
    return "\n".join(f"    .word {symbol}  /* {i} */" for i, symbol in enumerate(entries))


def config_header(report, build_id):
    r = report["resources"]
    clock, uart = r["clock"], r["uart"]
    pools = r["memory"]["pools"]
    values = dict(NODE_ID=report["capabilities"]["node_id"], AXI_BYTES=pools["axi"]["bytes"],
                  DTCM_BYTES=pools["dtcm"]["bytes"], CPU_HZ=clock["cpu_hz"],
                  FLASH_LATENCY=clock["flash_latency"], FLASH_WRHIGHFREQ=clock["flash_wrhighfreq"],
                  UART_BRR=uart["brr"],
                  UART_SELECTOR=int(clock["uart_source"] == "PLL2_Q"),
                  UART_PRIORITY=uart["irq_priority"], FRAME_TIMEOUT_MS=uart["timeout_ms"])
    for name in ("pll1", "pll2"):
        for key, value in clock[name].items():
            values[f"{name}_{key}".upper()] = value
    symbols = {"BUILD_ID": json.dumps(build_id)}
    for name in ("rx", "tx"):
        dma, pin = r["dma"][name], uart[name]["pin"]
        prefix = name.upper() + "_"
        fields = dict(PORT=ord(pin[1]) - ord("A"), PIN=int(pin[2:]), AF=uart[name]["af"],
                      BYTES=dma["bytes"], STREAM=dma["stream"], REQUEST=dma["request_id"],
                      IRQ=dma["irq_number"], PRIORITY=dma["irq_priority"])
        values.update({prefix + k: v for k, v in fields.items()})
        symbols[prefix + "HANDLER"] = handler(dma)
    lines = ["#ifndef SIANT_CONFIG_H", "#define SIANT_CONFIG_H"]
    lines.extend(f"#define {key} {value}u" for key, value in sorted(values.items()))
    lines.extend(f"#define {key} {value}" for key, value in sorted(symbols.items()))
    return "\n".join(lines + ["#endif", ""])


def vectors(node):
    def packet(kind, seq, body):
        frame = struct.pack("<2sBBBBHII", b"SA", 0, 1, kind, node, 1, 1, seq) + body
        return (frame + struct.pack("<I", zlib.crc32(frame))).hex()

    samples = []
    for seq, (name, code, a0, a1, a2) in enumerate((
        ("RESET", 2, 0, 0, 0),
        ("FILL", 0x13, 0x01000000, 32, 0xa5),
        ("COPY", 0x12, 0x02000000, 0x01000000, 32),
    )):
        request = struct.pack("<B3xIII16x", code, a0, a1, a2)
        reply = struct.pack("<HHI24x", 0, 0xffff, 1)
        samples.append(dict(op=name, request=packet(1, seq, request), response=packet(0x81, seq, reply)))
    return dict(node_id=node, epoch=1, samples=samples, expected_copy_hex="a5" * 32)


def generate(folder, report, build_id, hashes):
    project = folder / "project"
    project.mkdir()
    r = report["resources"]
    m = r["memory"]
    replacements = {"OPT": report["resolved"]["firmware"]["optimization"],
                    "VECTORS": vector_table(r), "PARTITION": int(m["partition"], 2),
                    "FLASH_BASE": hex(r["flash"]["origin"]), "FLASH_SIZE": r["flash"]["bytes"],
                    "ITCM_SIZE": m["itcm_bytes"], "STACK_SIZE": m["stack_bytes"]}
    for name, p in m["pools"].items():
        replacements[name.upper() + "_SIZE"] = p["bytes"]
        replacements[name.upper() + "_RESERVED"] = p["reserved_bytes"]
    for name, d in r["dma"].items():
        replacements[name.upper() + "_ADDRESS"] = hex(d["address"])
        replacements[name.upper() + "_BYTES"] = d["bytes"]

    ram = "boot_selftest" in report["capabilities"]
    image = "siant-selftest" if ram else "siant-command"
    extra = " " + " ".join(sorted(name for name in RAM_FILES if name.endswith(".c"))) if ram else ""
    flags = ("target_compile_definitions(siant-selftest.elf PRIVATE SIANT_RAM_SELFTEST=1)\n"
             "target_link_libraries(siant-selftest.elf PRIVATE m c gcc)") if ram else ""
    replacements.update(IMAGE=image, EXTRA_SOURCES=extra, SELFTEST_TARGET=flags)

    for path in sources(ram):
        if path.name not in TEMPLATES + RUNTIME + ("verify.py",) and not (ram and path.name in RAM_FILES):
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != hashes[path.name]:
            raise Invalid("SOURCE_CHANGED", path.name, "生成过程中源文件发生变化")
        if path.suffix == ".in":
            content = raw.decode("utf-8")
            for key, value in replacements.items():
                content = content.replace("@" + key + "@", str(value))
            (project / path.stem).write_text(content, encoding="utf-8")
        else:
            (project / path.name).write_bytes(raw)
    report["capabilities"]["build_id"] = build_id
    (project / "config.h").write_text(config_header(report, build_id), encoding="utf-8")
    (project / "vectors.json").write_text(encode(vectors(report["capabilities"]["node_id"])), encoding="utf-8")
    export(project, report)
    manifest = dict(schema_version=1, build_id=build_id, input_sha256=hashes,
                    source_sha256={p.name: digest(p) for p in project.iterdir()})
    if ram:
        manifest["image"] = image
    (project / "manifest.json").write_text(encode(manifest), encoding="utf-8")
    return project


def build(project, tools):
    # stage is a sibling of the publish directory and is never shipped as a build cache.
    binary = project.parent.parent / "cmake-build"
    log = run(["cmake", "-S", project, "-B", binary, "-G", "Ninja"])
    log += run(["cmake", "--build", binary, "--verbose"])
    folder = project.parent / "artifacts"
    folder.mkdir()
    (folder / "build.log").write_text(log, encoding="utf-8")
    image = json.loads((project / "manifest.json").read_text(encoding="utf-8")).get("image", "siant-command")
    if image not in ("siant-command", "siant-selftest"):
        raise Invalid("IMAGE", "manifest.image", "未登记的镜像类型", status=4)
    for ext in ("elf", "hex", "bin", "map"):
        path = binary / (image + "." + ext)
        shutil.copyfile(path, folder / path.name)
    try:
        inspection = inspect_image(project, folder)
    except ImageError as exc:
        raise Invalid("IMAGE", "artifacts", str(exc), status=4) from exc
    inspection.update(tools=tools, log_sha256=digest(folder / "build.log"))
    (folder / "build.json").write_text(encode(inspection), encoding="utf-8")
    return inspection
