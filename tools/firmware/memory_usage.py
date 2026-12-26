"""Independent high-water marks for native GNU Arm command/self-test bundles."""
import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from config import Invalid, encode
from rehearse import inspect_bundle


def require(value, name):
    if not value:
        raise Invalid("MEMORY", name, "无效或重叠的内存区间", status=4)


def region(name, origin, capacity, ranges, end=None):
    """Exclusive end. Account for leading, internal and trailing link gaps."""
    require(type(origin) is int and type(capacity) is int and 0 <= origin < 1 << 32 and
            0 < capacity <= (1 << 32) - origin and ranges, name)
    limit = origin + capacity
    payload = 0
    previous = origin
    gaps = []
    parts = []
    for label, (at, n) in sorted(ranges.items(), key=lambda x: x[1][0]):
        require(type(at) is int and type(n) is int and previous <= at and 0 < n <= limit - at, name)
        if at > previous:
            gaps.append(dict(begin=previous, end=at))
        previous = at + n
        payload += n
        parts.append(dict(section=label, begin=at, end=previous))
    if end is None:
        end = previous
    require(type(end) is int and previous <= end <= limit, name)
    if previous < end:
        gaps.append(dict(begin=previous, end=end))
    return dict(begin=origin, limit=limit, capacity_bytes=capacity, used_end=end,
                section_bytes=payload, gap_bytes=end - origin - payload,
                span_bytes=end - origin, tail_bytes=limit - end, gaps=gaps, sections=parts)


def accounting(verified, resources):
    mem, flash = resources["memory"], resources["flash"]
    sections, loads = verified["sections"], verified["loads"]
    # A relocated ITCM or DTCM section contributes to both the Flash load
    # footprint and the runtime allocation. The two views must stay separate.
    image = {}
    for name, s in sections.items():
        if s["noload"]:
            continue
        start, size = s["base"], s["bytes"]
        mapped = [p["base"] + start - p["runtime"] for p in loads
                  if p["runtime"] <= start and start + size <= p["runtime"] + p["bytes"]]
        require(len(mapped) == 1, name)
        image[name] = (mapped[0], size)
    origin = flash["origin"]
    end = max(p["base"] + p["bytes"] for p in loads)
    require(verified["bin_base"] == origin and verified["flash_used"] == end - origin and
            verified["flash_free"] == origin + flash["bytes"] - end, "flash")
    result = {"flash": region("flash", origin, flash["bytes"], image, end)}
    used = set()

    def add(name, origin, limit, *members):
        require(not used.intersection(members), name)
        used.update(members)
        result[name] = region(name, origin, limit - origin,
                              {k: (sections[k]["base"], sections[k]["bytes"]) for k in members})

    add("itcm", 0, mem["itcm_bytes"], ".itcm")
    for name in ("axi", "dtcm"):
        p = mem["pools"][name]
        base = p["physical_base"]
        start, end = base + p["bytes"], base + p["region_bytes"]
        add(name + "_pool", base, start, "." + name + "_pool")
        if name == "axi":
            add("axi_maps", start, end, ".valid")
        else:
            # Count everything from SYSTEM origin to the last section. The
            # remaining gap to the fixed stack is the only free tail here.
            bottom = end - mem["stack_bytes"]
            add("dtcm_system", start, bottom, ".data", ".diagnostic", ".bss")
            add("dtcm_stack", bottom, end, ".stack")
    d2 = mem["dma_region"]
    add("d2_dma", d2["base"], d2["base"] + d2["bytes"], ".dma_rx", ".dma_tx")
    require(set(sections) == used | {".isr_vector", ".text", ".identity"}, "sections")
    return result


def inspect(target, source, ram=False):
    with TemporaryDirectory(prefix="siant-memory-") as path:
        _, _, verified, report, _ = inspect_bundle(Path(path), target, source, ram=ram)
    image = "siant-selftest" if ram else "siant-command"
    return dict(schema_version=1, ok=True, image=image, build_id=verified["build_id"],
                binary_sha256=verified["sha256"][image + ".bin"],
                regions=accounting(verified, report["resources"]), stack_peak_bytes=None,
                independently_rebuilt=True, hardware_verified=False, deployable=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--selftest", action="store_true", help="Accept a build-selftest bundle only")
    args = parser.parse_args()
    try:
        sys.stdout.write(encode(inspect(args.target, args.input, args.selftest)))
    except (Invalid, OSError) as exc:
        if isinstance(exc, OSError):
            exc = Invalid("IO", "input", str(exc), status=5)
        sys.stderr.write(encode(dict(schema_version=1, ok=False, error=exc.error)))
        return exc.status
    return 0


if __name__ == "__main__":
    sys.exit(main())
