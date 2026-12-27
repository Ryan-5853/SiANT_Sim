"""Reconcile MCU load receipts with the immutable image outside the CPU sandbox."""
from bisect import bisect_right
from collections import Counter
import struct

from test_auto19 import hand, require, segment

W, NEXT, AXI = 0x01000000, 0x01000000+65088, 0x24000000
# Output-channel rows held by each node, derived from the matrix shapes.
TILES = {"self_attn.q_proj": ([144], range(4)), "self_attn.o_proj": ([144], range(4)),
         "mlp.gate_proj": ([226, 226, 226, 90], (0, 1)), "mlp.up_proj": ([226, 226, 226, 90], (2, 3)),
         "mlp.down_proj": ([42, 42, 60], range(4))}


def partitions(manifest):
    """Generate expected source and destination intervals solely from the 150 tensor definitions."""
    tensors = {t["name"]: t for t in manifest["tensors"]}
    slots, ranges = {}, {}
    for layer in range(30):
        for op, (rows, nodes) in TILES.items():
            name = f"model.layers.{layer}.{op}.weight"
            t = tensors[name]
            stride = 768 if op == "mlp.down_proj" else 288
            channels = len(nodes)*sum(rows)
            require(t["shape"] == [channels, 2*stride] and t["bytes"] == channels*stride and
                    t["dtype"] == "i4" and t["access"] == "read-only", "wrong packed tensor " + name)
            at = t["offset"]
            for node in nodes:
                for part, count in enumerate(rows):
                    size = count*stride
                    require(at not in slots and size <= 65088, "overlapping or oversized matrix tile")
                    slots[at] = (node, 0x14 if part else 0x10, NEXT if part % 2 else W, size)
                    at += size
            require(at == t["offset"]+t["bytes"], "partial projection")
            ranges[name] = [t["offset"], at, len(nodes)*len(rows)]
    require(len(slots) == 1080 and len(ranges) == 150, "incomplete matrix geometry")
    return slots, ranges


def check_short(failure, first, block):
    expected = hand.frame(0, 1, 5, [struct.pack("<HH7I", 14, 1, 1, 4, 0, 0, 0, 0, 0)], 255)
    require(failure["request"] == first["request"] and
            failure["reply"] == failure["retry"] == expected.hex() and
            failure["segments"] == [4096]*10+[511] and failure["valid_bytes"] == 0 and
            failure["validity_sha256"] == segment.digest(bytes(41472//8)) and failure["lease_released"]
            and failure["stale_probe"] == 1 and failure["prefix_sha256"] == segment.digest(block[:-1])
            and failure["last_after"] == failure["last_before"] == 0x6b != block[-1], "incorrect short tail")
    before, after, rx = failure["before"], failure["after"], failure["rx"]
    require(after["peer"] == dict(before, load_bytes=before["load_bytes"]+41471,
                                   dma_segments=before["dma_segments"]+11)
            and after["peer"]["dma_commits"] == before["dma_commits"] == 7
            and after["state"][:3] == [8, 7, 1] and rx["bytes"] == 116 and rx["cursor"] == rx["received"]
            and rx["before_sha256"] != rx["after_sha256"], "failed request changed the commit boundary")


def check_first(node, first, actual, block):
    w, seq, gen = 4+node, 5 if node == 0 else 1, 3 if node == 0 else 1
    command = bytes.fromhex(first["request"])
    require((first["seq"], first["window"], first["generation"], first["local"], first["bytes"])
            == (seq, w, gen, W, 41472) and command[16:-4:32] == bytes([0x10, 0x10, 0x2a])
            and struct.unpack_from("<4I", command, 52) == (W, w, gen, 41472), "wrong first packed LOAD")
    pieces = []
    for offset in range(0, 41472, 4096):
        chunk = block[offset:offset+4096]
        pieces.append(dict(local=AXI+offset, ospi=w*65536+offset, size=len(chunk), sha256=segment.digest(chunk)))
    require(actual == pieces, "wrong AXI, OCTOSPI or bytes at the first weight")


def check_loads(manifest_path, result, image_sha256):
    manifest = segment.assets.load_manifest(manifest_path, verify_image=True)
    require(manifest["image"]["sha256"] == image_sha256 and
            manifest["converter"] == segment.locked.CANON, "image changed after execution")
    slots, ranges = partitions(manifest)
    projection_offsets = {span[0] for span in ranges.values()}
    order = sorted((t["offset"], t["bytes"]) for t in manifest["tensors"])
    offsets = [p for p, _ in order]
    size = manifest["image"]["bytes"]
    arm, common = result["arm"]["observations"], result["arm"]["common"]
    loads, nodes = arm["loads"], arm["hal19"]["nodes"]
    count, checked, image_copies, projected = 0, 0, 0, 0
    # The LM head reuses the embedding and its scales. The selected token
    # must be the only extra image read, including when a slice spans it.
    tensors = {t["name"]: t for t in manifest["tensors"]}
    selected = [(tensors[name]["offset"]+504*n, n) for name, n in
                (("model.embed_tokens.weight", 576), ("model.embed_tokens.weight.scale", 4))]
    expected, edges = Counter({0: 1, size: -1}), Counter()
    for at, n in selected:
        expected[at] += 1
        expected[at+n] -= 1
    sizes, generations, individual = [Counter() for _ in range(4)], set(), [0]*4
    with segment.assets.checked_open(manifest_path.parent/"weights.bin", size=size) as weights:
        for i, row in enumerate(nodes):
            weights.seek(ranges["model.layers.0.self_attn.q_proj.weight"][0]+41472*i)
            first = weights.read(41472)
            check_first(i, common["first_weight"][i], row["first_weight_segments"], first)
            if i == 0:
                check_short(result["fault"], common["first_weight"][0], first)
        for node, seq, w, gen, op, src, logical, physical, n, digest in loads:
            require(node in range(4) and 1 <= seq <= common["workload_by_endpoint"][str(node)] and
                    w in (node, node+4) and gen > 0 and (w, gen) not in generations and op in (0x10, 0x14)
                    and 0 < n <= 65536 and AXI <= physical <= AXI+262144-n
                    and logical-W == physical-AXI, "invalid or repeated MCU receipt")
            generations.add((w, gen))
            sizes[node][str(n)] += 1
            count += n
            if src >= size:
                continue
            index = bisect_right(offsets, src)-1
            start, extent = order[index]
            require(index >= 0 and src+n <= start+extent, "image padding or tensor boundary crossed")
            weights.seek(src)
            data = weights.read(n)
            require(len(data) == n and segment.digest(data) == digest, "loaded bytes differ from model image")
            edges[src] += 1
            edges[src+n] -= 1
            image_copies += 1
            checked += n
            if start in projection_offsets:
                require(src in slots and slots.pop(src) == (node, op, logical, n),
                        "unexpected packed projection range")
                individual[node] += 1
                projected += n
    require(not slots and individual == [270]*4 and projected == 49766400, "missing packed ranges")
    require(edges == expected and checked == size+580 and image_copies == 2343,
            "unexpected image gap or multiple read")
    require(count == arm["arm_read_bytes"] and sizes == common["loads"] and
            len(loads) == sum(sum(x.values()) for x in sizes), "load count or volume differs")
    return dict(receipts=len(loads), load_bytes=count, image_receipts=image_copies, image_load_bytes=checked,
                image_extent=size, extra_ranges=selected,
                other_bytes=count-checked, packed_bytes=projected, packed_receipts_by_node=individual,
                ranges=ranges, receipts_sha256=segment.digest(segment.encoded(loads)))
