#include "check.hpp"
#include "siant/w8a8.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <iostream>

namespace test {
using namespace siant;

void plan() {
    auto p = make_plan({}, {});
    EQ(p.batches.size(), 548u);
    EQ(p.partitions.size(), 4u);
    EQ(p.tile_rows, 16u);
    EQ(p.x.address, 0x01000000u);
    EQ(p.s.address, 0x01001000u);
    EQ(p.u.address, 0x01005000u);
    EQ(p.y.address, 0x01006000u);
    for (const auto& shard : p.partitions) {
        EQ(shard.peak_axi, 143392u);
        EQ(shard.peak_dtcm, 4096u);
        EQ(shard.high_axi, 0x29000u);
        EQ(shard.local("S").address, 0x01021000u);
        EQ(shard.local("U").address, 0x01022000u);
        EQ(shard.local("D").address, 0x02000000u);
    }
    auto tail = make_plan({4, 4099}, {});
    EQ(tail.partitions[0].rows, 1024u);
    EQ(tail.partitions[3].rows, 1025u);
    EQ(tail.partitions[3].local("S").size, 4100u);
    EQ(tail.partitions[3].local("U").address, 0x01022020u);
    EQ(tail.batches.back().records[0].a[0], 7u);
    EQ(tail.batches.back().records[0].a[4], 4100u);
    auto refuses = [](Workload w, Hardware h) {
        try { (void)make_plan(w, h); }
        catch (const std::invalid_argument&) { return true; }
        return false;
    };
    Hardware small;
    small.storage.window_bytes = 32768;
    CHECK(refuses({}, small));
    EQ(make_plan({4, 4096, true, true}, small).tile_rows, 8u);
    small.pools.axi_bytes = 65536;
    CHECK(refuses({}, small));
    auto fitted = make_plan({4, 4096, true, true}, small);
    CHECK(fitted.partitions[0].peak_axi <= 65536);
    CHECK(fitted.partitions[0].high_axi <= 65536);
    CHECK(refuses({8}, {}));
    CHECK(!refuses({8, 4096, false}, {}));
    small.storage.ddr_bytes = 0x01006000u + 16383u;
    CHECK(refuses({4, 4096, true, true}, small));
}

void w8a8() {
    auto plan = make_plan({}, {});
    auto run = execute_plan(plan, {}, {}, true);
    const auto& result = run.schedule;
    if (result.status != Status::ok)
        std::cerr << "failed batch " << result.failed_batch << '\n';
    EQ(result.status, Status::ok);
    CHECK(run.checked);
    CHECK(!run.mismatch);
    EQ(run.partial.size(), 4096u);
    EQ(run.output.size(), 16384u);
    for (int row = 0; row < 4096; ++row) {
        const auto partial = 3 * (row % 5 - 2) + 2;
        EQ(run.partial[row], 2048 * partial);
        EQ(read_f32(run.output, row), 128 * partial * (1 + row % 7));
    }
    std::uint64_t macs = 0, reads = 0, writes = 0, ddr_reads = 0, ddr_writes = 0;
    std::uint64_t mcu_frames = 0, control_frames = 0, uart = 0, control = 0, instructions = 0;
    std::vector<Slot> ddr_slots, control_slots;
    for (const auto& tx : result.transactions) {
        EQ(tx.status, Status::ok);
        EQ(tx.request_frames, 1u);
        EQ(tx.response_frames, 1u);
        if (tx.route.endpoint < 128) {
            ++mcu_frames;
            uart += tx.request_bytes + tx.response_bytes;
            instructions += tx.instructions;
        } else {
            ++control_frames;
            control += tx.request_bytes + tx.response_bytes;
        }
        macs += tx.macs;
        reads += tx.data_read_bytes;
        writes += tx.data_write_bytes;
        ddr_reads += tx.ddr_read_bytes;
        ddr_writes += tx.ddr_write_bytes;
        for (const auto& event : tx.events) {
            if (event.resource == "ddr" && event.type == "transfer_start") ddr_slots.push_back(event.slot);
            if (event.resource == "control" &&
                (event.type == "request_start" || event.type == "response_start"))
                control_slots.push_back(event.slot);
        }
    }
    EQ(macs, 16777216u);
    EQ(reads, 16810000u);
    EQ(writes, 16384u);
    EQ(ddr_reads, reads);
    EQ(ddr_writes, writes);
    EQ(mcu_frames, 272u);
    EQ(instructions, 784u);
    EQ(control_frames, 276u);
    EQ(uart, 44672u);
    EQ(control, 28704u);
    EQ(ddr_slots.size(), 272u);
    EQ(control_slots.size(), 552u);
    for (auto* lane : {&ddr_slots, &control_slots}) {
        std::sort(lane->begin(), lane->end(), [](Slot a, Slot b) { return a.start < b.start; });
        Time end = 0;
        for (auto slot : *lane) {
            CHECK(slot.start >= end);
            end = slot.end;
        }
        CHECK(end <= result.elapsed);
    }
    std::cout << "W8A8 4 nodes: " << result.elapsed << " ns, " << macs << " MAC\n";
}
} // namespace test
