#include "experiment.hpp"
#include "diagnostics.hpp"
#include "siant/session.hpp"

#include <cmath>
#include <iomanip>
#include <type_traits>
#include <iostream>
#include <limits>

namespace simulation {
using namespace siant;
using namespace siant::llama;
namespace {
template<class T>
void values(const std::vector<T>& v) {
    std::cout << '[';
    for (std::size_t i = 0; i < v.size(); ++i) {
        if (i) std::cout << ',';
        // JSON readers commonly parse the literal -0 as the integer 0.
        // Preserve the sign of every binary32 checkpoint during text round trips.
        if constexpr (std::is_floating_point_v<T>) {
            if (v[i] == 0 && std::signbit(v[i])) {
                std::cout << "-0.0";
                continue;
            }
        }
        std::cout << v[i];
    }
    std::cout << ']';
}

void optional(std::optional<Size> value) {
    if (value) std::cout << *value;
    else std::cout << "null";
}

void model_info(const Layout& layout) {
    const auto& m = layout.model;
    std::cout << "{\"id\":\"" << m.id << "\",\"precision\":\"" << name(m.precision)
              << "\",\"layers\":" << m.layers << ",\"hidden_size\":" << m.hidden
              << ",\"intermediate_size\":" << m.intermediate << ",\"heads\":" << m.heads
              << ",\"kv_heads\":" << m.kv_heads << ",\"head_dim\":" << m.dim
              << ",\"rotary_dim\":" << m.dim << ",\"theta\":" << m.theta
              << ",\"epsilon\":" << m.epsilon << ",\"context\":" << m.capacity
              << ",\"vocab_size\":" << m.vocabulary
              << ",\"interleaved\":false,\"bias\":false,\"tied_embeddings\":true"
              << ",\"aliases\":{\"lm_head.weight\":\"model.embed_tokens.weight\"}"
              << ",\"image_bytes\":" << layout.image_bytes
              << ",\"source\":\"" << (m.external ? "weights.bin" : "OPERATORS 6.3") << "\"}";
}

void allocations(const Layout& layout) {
    std::cout << '[';
    bool comma = false;
    for (const auto& obj : layout.tensors) {
        if (comma) std::cout << ',';
        comma = true;
        const bool writable = obj.role == Role::scratch || obj.role == Role::cache;
        const auto r = obj.region;
        std::cout << "{\"space\":\"DDR\",\"node\":null,\"id\":\"" << obj.name
                  << "\",\"role\":\"" << name(obj.role)
                  << "\",\"dtype\":\"" << name(obj.type)
                  << "\",\"address\":" << r.address << ",\"valid_bytes\":" << r.size
                  << ",\"allocated_bytes\":" << (std::uint64_t{r.size}+31) / 32 * 32
                  << ",\"alignment\":32,\"access\":\"" << (writable ? "rw" : "r")
                  << "\",\"initial\":\"" << (writable ? "invalid" :
                      obj.role == Role::rotation ? "rope" : layout.model.external ? "image" : "synthetic")
                  << "\",\"lifetime\":\"" << (obj.role == Role::scratch ? "position" : "session")
                  << "\",\"ordinal\":" << obj.ordinal << ",\"shape\":[";
        if (obj.role == Role::cache)
            std::cout << layout.model.layers << ',' << layout.model.kv_heads << ','
                      << layout.model.capacity << ',';
        else if (obj.role == Role::matrix || obj.role == Role::rotation)
            std::cout << obj.rows << ',';
        std::cout << obj.columns << "],\"scale\":";
        if (obj.type == Type::f32) std::cout << "null";
        else std::cout << '"' << obj.name << ".scale\"";
        if (obj.role == Role::norm)
            std::cout << ",\"owner_node\":" << layout.norm_owner(obj)
                      << ",\"local_slot\":\"" << layout.norm_slot(obj) << "\"";
        std::cout << '}';
    }
    for (Size i = 0; i < layout.options.nodes; ++i) {
        for (const auto& local : layout.locals)
            std::cout << ",{\"space\":\"" << (local.region.address < dtcm ? "AXI" : "DTCM")
                      << "\",\"node\":" << i << ",\"id\":\"" << local.name
                      << "\",\"address\":" << local.region.address << ",\"valid_bytes\":"
                      << local.region.size << ",\"allocated_bytes\":" << local.occupied
                      << ",\"alignment\":32,\"access\":\"rw\",\"initial\":\"invalid\""
                      << ",\"lifetime\":\"session\",\"dtype\":\"raw\"}";
    }
    std::cout << ']';
}

void checkpoints(const Step& step) {
    if (step.logits.empty()) {
        std::cout << "\"layers\":null,\"logits\":null";
        return;
    }
    std::cout << "\"layers\":[";
    for (Size i = 0; i < step.checkpoints.size(); ++i) {
        if (i) std::cout << ',';
        const auto& c = step.checkpoints[i];
        std::cout << "{\"layer\":" << i << ",\"q\":";
        values(c.q);
        std::cout << ",\"q_rope\":";
        values(c.q_rope);
        std::cout << ",\"k\":";
        values(c.k);
        std::cout << ",\"v\":";
        values(c.v);
        std::cout << ",\"heads\":";
        values(c.heads);
        std::cout << ",\"h\":";
        values(c.h);
        std::cout << ",\"x\":";
        values(c.x);
        std::cout << '}';
    }
    std::cout << "],\"logits\":";
    values(step.logits);
}

// A real model produces thousands of transactions per position. Keep the
// byte-exact ledger and service intervals but stream rows as they retire.
void services(const Transaction& tx, Time offset) {
    bool comma = false;
    auto emit = [&](std::string_view lane, Slot slot, std::uint16_t index) {
        if (comma) std::cout << ',';
        comma = true;
        std::cout << "[\"" << lane << "\"," << plus_ns(offset, slot.ready)
                  << ',' << plus_ns(offset, slot.start) << ',' << plus_ns(offset, slot.end)
                  << ',' << index << ']';
    };
    const Observation* blocked = nullptr;
    for (const auto& e : tx.events) {
        if (e.type == "wait_start") blocked = &e;
        if (e.type == "wait_end") {
            emit("wait", e.slot, e.instruction);
            blocked = nullptr;
        }
        if (e.type == "transfer_start" || e.type == "instruction_start" ||
            e.type == "request_start" || e.type == "response_start" ||
            e.type == "host_dispatch_start")
            emit(e.resource, e.slot, e.instruction);
    }
    // A different endpoint can stop the clock before this ready batch
    // acquires the Host. There is no command frame or service reservation.
    if (tx.cancelled && !tx.events.empty() && tx.events.back().type == "host_dispatch_ready")
        emit("host_dispatch_wait", {tx.ready_ns, tx.ready_ns, tx.end_ns}, no_index);
    if (blocked)
        emit("wait", {blocked->time_ns, blocked->time_ns, tx.end_ns}, blocked->instruction);
}

void segment(const Step& s, Size offset, bool stream, bool detailed, const Hardware& hw) {
    const auto& program = s.program;
    std::cout << "{\"position\":" << program.position << ",\"input_id\":" << program.input_id
              << ",\"phase\":\"" << s.phase << "\",\"past_after\":" << s.past_after
              << ",\"start_ns\":" << s.start_ns << ",\"end_ns\":" << s.end_ns
              << ",\"host_start_ns\":";
    if (s.host_read) std::cout << s.host_read->start;
    else std::cout << "null";
    std::cout << ",\"failed_batch\":";
    if (s.schedule.failed_batch) std::cout << offset + s.schedule.failed_batch;
    else std::cout << "null";
    std::cout << ',';
    checkpoints(s);
    if (stream) std::cout << "}\n";
    else std::cout << ",\"batches\":[";
    for (Size i = 0; i < program.batches.size(); ++i) {
        if (i && !stream) std::cout << ',';
        const auto& b = program.batches[i];
        const auto& mark = program.marks[i];
        const Size id = offset + i + 1;
        std::cout << "{\"batch\":" << id << ",\"endpoint\":" << +b.endpoint
                  << ",\"stage\":\"" << mark.stage << "\",\"tensor\":\"" << mark.tensor
                  << "\",\"rows\":" << mark.rows << ",\"first_row\":";
        optional(mark.first_row);
        std::cout << ",\"layer\":";
        optional(mark.layer);
        std::cout << ",\"kv_head\":";
        optional(mark.head);
        std::cout << ",\"block\":";
        optional(b.block);
        std::cout << ",\"predecessors\":[";
        for (Size j = 0; j < b.predecessors.size(); ++j) {
            if (j) std::cout << ',';
            std::cout << offset + b.predecessors[j];
        }
        std::cout << "],\"records\":[";
        write_records(b.records);
        std::cout << ']';
        if (stream) std::cout << ",\"position\":" << program.position;
        std::cout << ",\"tx\":";
        const auto& trace = s.schedule.transactions;
        const bool submitted = i < trace.size() && trace[i].request_frames;
        if (submitted) write_batch(trace[i], s.start_ns, id);
        else std::cout << "null";
        if (stream) {
            std::cout << ",\"services\":[";
            if (i < trace.size()) services(trace[i], s.start_ns);
            std::cout << ']';
        }
        if (detailed || !stream) {
            std::cout << ",\"events\":[";
            if (i < trace.size()) write_events(trace[i], s.start_ns, id, hw);
            std::cout << ']';
        }
        std::cout << (stream ? "}\n" : "}");
    }
    if (!stream) std::cout << "]}";
}
} // namespace

int run_llama(const Hardware& hw, Policy policy, bool numeric, Model model, Options options,
              const Prompt& prompt, const std::filesystem::path& image) {
    const auto layout = make_layout(std::move(model), options, hw);
    const bool stream = layout.model.external, detailed = policy.trace;
    if (stream) std::ios::sync_with_stdio(false);
    std::cout << std::boolalpha << std::setprecision(std::numeric_limits<float>::max_digits10);
    std::cout << "{\"model\":";
    model_info(layout);
    std::cout << ",\"precision\":\"" << name(layout.model.precision)
              << "\",\"node_count\":" << options.nodes << ",\"kv_block\":" << options.block
              << ",\"tile_rows\":" << options.tile_rows
              << ",\"windows_per_node\":" << options.windows_per_node
              << ",\"window_count\":" << hw.storage.windows
              << ",\"window_bytes\":" << hw.storage.window_bytes
              << ",\"schedule\":\"" << name(options.strategy) << "\""
              << ",\"norm_policy\":\"" << name(options.norms) << "\""
              << ",\"norm_reserved_bytes_per_node\":" << layout.norm_reserved_bytes
              << ",\"ddr_allocated_bytes\":" << layout.ddr_bytes
              << ",\"kv_capacity_bytes\":" << 2ull * layout.tensor("Kcache").region.size
              << ",\"nodes\":[";
    for (Size i = 0; i < options.nodes; ++i) {
        if (i) std::cout << ',';
        std::cout << "{\"node\":" << i << ",\"peak_axi_bytes\":" << layout.peak_axi
                  << ",\"peak_dtcm_bytes\":" << layout.peak_dtcm
                  << ",\"axi_high_water_bytes\":" << layout.peak_axi
                  << ",\"dtcm_high_water_bytes\":" << layout.peak_dtcm
                  << ",\"axi_gap_bytes\":0}";
    }
    std::cout << "],\"allocations\":";
    allocations(layout);
    if (stream) std::cout << "}\n";
    else std::cout << ",\"segments\":[";
    Size offset = 0;
    Size issue_offset = 0;
    std::vector<PlanIssue> issues;
    policy.trace = true; // resource summaries observe every service
    const auto result = infer(layout, hw, policy, numeric, prompt, [&](Step&& step) {
        if (offset && !stream) std::cout << ',';
        segment(step, offset, stream, detailed, hw);
        if (!step.schedule.issues.empty()) {
            issue_offset = offset;
            issues = std::move(step.schedule.issues);
        }
        offset += static_cast<Size>(step.program.batches.size());
    }, image);
    std::cout << (stream ? "{\"startup\":" : "],\"startup\":");
    if (result.startup.failed) {
        // Retain only the failed handshake. Its clock starts at zero and
        // has no workload batch, token position or committed KV range.
        write_batch(*result.startup.failed, 0, 0);
        std::cout << ",\"startup_events\":[";
        write_events(*result.startup.failed, 0, 0, hw);
        std::cout << ']';
    } else std::cout << "null";
    std::cout << ",\"stage\":\"" << result.startup.stage << "\",\"status\":\""
              << name(result.status) << "\",\"stop_reason\":\"" << result.stop_reason
              << "\",\"sim_time_ns\":" << result.elapsed << ",\"wall_time_ns\":" << result.wall_ns
              << ",\"past\":" << result.past << ",\"input_ids\":";
    values(result.input_ids);
    std::cout << ",\"generated_ids\":";
    values(result.generated_ids);
    std::cout << ",\"replayed_ids\":";
    values(result.replayed_ids);
    std::cout << ",\"token_times_ns\":";
    values(result.token_times);
    write_plan_issues(std::cout, issues, issue_offset);
    std::cout << "}\n";
    return result.status == Status::ok ? 0 : 3;
}
} // namespace simulation
