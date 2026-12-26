#include "experiment.hpp"
#include "diagnostics.hpp"

#include <iostream>

namespace simulation {
using namespace siant;
namespace {
void describe(const W8Plan& p) {
    std::cout << "{\"schema_version\":\"0.1\",\"workload\":\"gemv-4096-w8a8\""
              << ",\"rows\":" << p.workload.rows << ",\"columns\":" << width
              << ",\"tile_rows\":" << p.tile_rows << ",\"schedule\":\""
              << (p.workload.pipeline ? "pipeline" : "serial")
              << "\",\"allocations\":[";
    auto shared = [](std::string_view id, SharedRegion r, std::string_view dtype, bool output) {
        std::cout << "{\"space\":\"DDR\",\"id\":\"" << id << "\",\"node\":null"
                  << ",\"address\":" << r.address << ",\"valid_bytes\":" << r.size
                  << ",\"allocated_bytes\":" << r.size << ",\"alignment\":32"
                  << ",\"dtype\":\"" << dtype << "\",\"access\":\"" << (output ? "rw" : "r")
                  << "\",\"lifetime\":\"run\",\"initial\":\""
                  << (output ? "invalid" : "synthetic-w8a8") << "\"}";
    };
    shared("W", p.w, "I8", false);
    std::cout << ',';
    shared("X", p.x, "I8", false);
    std::cout << ',';
    shared("S", p.s, "F32", false);
    std::cout << ',';
    shared("U", p.u, "F32", false);
    std::cout << ',';
    shared("Y", p.y, "F32", true);
    for (const auto& node : p.partitions) {
        for (const auto& obj : node.locals) {
            const auto dtype = obj.id == "A" || obj.id == "B" || obj.id == "X" ? "I8" :
                               obj.id == "D" ? "I32" : "F32";
            std::cout << ",{\"space\":\"" << (obj.region.address >= dtcm ? "DTCM" : "AXI")
                      << "\",\"id\":\"" << obj.id << "\",\"node\":" << node.node
                      << ",\"address\":" << obj.region.address << ",\"valid_bytes\":" << obj.region.size
                      << ",\"allocated_bytes\":" << obj.occupied() << ",\"alignment\":" << obj.alignment
                      << ",\"dtype\":\"" << dtype << "\",\"access\":\"rw\""
                      << ",\"lifetime\":\"run\",\"initial\":\"invalid\"}";
        }
    }
    std::cout << "],\"batches\":[";
    for (std::size_t i = 0; i < p.batches.size(); ++i) {
        const auto& b = p.batches[i];
        if (i) std::cout << ',';
        std::cout << "{\"batch\":" << i + 1 << ",\"endpoint\":" << +b.endpoint << ",\"block\":";
        if (b.block) std::cout << *b.block;
        else std::cout << "null";
        std::cout << ",\"predecessors\":[";
        for (std::size_t j = 0; j < b.predecessors.size(); ++j) {
            if (j) std::cout << ',';
            std::cout << b.predecessors[j];
        }
        std::cout << "],\"records\":[";
        write_records(b.records);
        std::cout << "]}";
    }
    std::cout << "]}";
}

void describe_nodes(const W8Plan& p) {
    std::cout << '[';
    for (const auto& node : p.partitions) {
        if (node.node) std::cout << ',';
        std::cout << "{\"node\":" << node.node << ",\"first_row\":" << node.first
                  << ",\"rows\":" << node.rows << ",\"peak_axi_bytes\":" << node.peak_axi
                  << ",\"peak_dtcm_bytes\":" << node.peak_dtcm
                  << ",\"axi_high_water_bytes\":" << node.high_axi
                  << ",\"dtcm_high_water_bytes\":" << node.high_dtcm
                  << ",\"axi_gap_bytes\":" << node.high_axi - node.peak_axi << '}';
    }
    std::cout << ']';
}
} // namespace

int run_w8a8(const Hardware& hw, Policy policy, bool numeric, Workload work) {
    const auto plan = make_plan(work, hw);
    const auto result = execute_plan(plan, hw, policy, numeric);
    const auto& run = result.schedule;
    std::cout << std::boolalpha
              << "{\"stage\":\"" << result.stage << "\",\"status\":\""
              << (result.mismatch ? "MISMATCH" : name(run.status))
              << "\",\"sim_time_ns\":" << run.elapsed << ",\"wall_time_ns\":" << result.wall_ns
              << ",\"schedule\":\"" << (work.pipeline ? "pipeline" : "serial") << '"'
              << ",\"node_count\":" << work.nodes << ",\"rows\":" << work.rows
              << ",\"columns\":" << width << ",\"tile_rows\":" << plan.tile_rows
              << ",\"window_count\":" << hw.storage.windows
              << ",\"window_bytes\":" << hw.storage.window_bytes
              << ",\"windows_per_node\":" << (work.pipeline ? 2 : 1)
              << ",\"numeric_checked\":" << result.checked << ",\"numeric_valid\":";
    if (result.checked) std::cout << !result.mismatch;
    else std::cout << "null";
    std::cout << ",\"mismatch_row\":";
    if (result.mismatch) std::cout << *result.mismatch;
    else std::cout << "null";
    std::cout << ",\"failed_batch\":";
    if (run.failed_batch) std::cout << run.failed_batch;
    else std::cout << "null";
    write_plan_issues(std::cout, run.issues);
    std::cout << ",\"output_hex\":";
    if (result.checked) std::cout << '"' << hex(result.output) << '"';
    else std::cout << "null";
    std::cout << ",\"partial_i32\":";
    if (result.checked) {
        std::cout << '[';
        for (std::size_t i = 0; i < result.partial.size(); ++i) {
            if (i) std::cout << ',';
            std::cout << result.partial[i];
        }
        std::cout << ']';
    } else std::cout << "null";
    std::cout << ",\"nodes\":";
    describe_nodes(plan);
    std::cout << ",\"plan\":";
    describe(plan);
    std::cout << ",\"batches\":[";
    bool comma = false;
    for (std::size_t i = 0; i < run.transactions.size(); ++i) {
        const auto& tx = run.transactions[i];
        if (!tx.request_frames) continue;
        if (comma) std::cout << ',';
        write_batch(tx, 0, result.stage == "workload" ? i + 1 : 0);
        comma = true;
    }
    std::cout << "],\"events\":[";
    comma = false;
    for (std::size_t i = 0; i < run.transactions.size(); ++i) {
        const auto& tx = run.transactions[i];
        if (tx.events.empty()) continue;
        if (comma) std::cout << ',';
        write_events(tx, 0, result.stage == "workload" ? i + 1 : 0, hw);
        comma = true;
    }
    std::cout << "]}\n";
    return run.status != Status::ok ? 3 : result.mismatch ? 4 : 0;
}
} // namespace simulation
