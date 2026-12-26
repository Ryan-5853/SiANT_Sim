#pragma once
#include "siant/experimental/qwen_execute.hpp"

// The prefix runner supplies the same verified image handles as the
// unconstrained checker. No snapshot value participates in execution.
namespace {
namespace bounded = siant::qwen::bounded;
using Sources = std::vector<std::unique_ptr<Source>>;

void layout_file(const bounded::Model& model, const bounded::Device& device) {
    std::ofstream out;
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out.open("layout.json");
    const auto& traffic = device.totals().objects;
    auto table = [&](const char* name, const bounded::Layout& layout, std::uint64_t base) {
        out << '"' << name << "\":[";
        bool comma = false;
        for (const auto& object : layout.entries()) {
            if (comma) out << ',';
            comma = true;
            // All labels are generated from fixed role names and integers.
            out << "{\"name\":\"" << object.name << "\",\"address\":" << object.range.address + base
                << ",\"bytes\":" << object.range.size
                << ",\"writable\":" << (object.writable ? "true" : "false");
            if (!base) {
                const auto& count = traffic.at(object.range.address);
                out << ",\"read_bytes\":" << count.reads << ",\"write_bytes\":" << count.writes;
            }
            out << '}';
        }
        out << ']';
    };
    out << "{\"schema_version\":\"0.1\",\"alignment\":32,";
    table("ddr", model.layout, 0);
    out << ',';
    table("axi", device.axi_objects(), siant::axi);
    out << ',';
    table("dtcm", device.dtcm_objects(), siant::dtcm);
    out << "}\n";
    out.close();
}

void device_report(const bounded::Model& model, const bounded::Device& device, bool trace) {
    const auto& t = device.totals();
    const auto& limits = model.limits;
    std::uint64_t read = 0, written = 0, weights = 0;
    for (const auto& [start, bytes] : t.objects) {
        read += bytes.reads;
        written += bytes.writes;
        if (start < model.weight_bytes) weights += bytes.reads;
    }
    require(t.requests == t.replies && t.prefetch_bytes == read && t.flush_bytes == written &&
            t.load_bytes == read && t.store_bytes == written, "inconsistent physical transfer count");
    std::cout << ",\"external_tensor_bytes\":" << t.traffic()
              << ",\"weight_read_bytes\":" << weights
              << ",\"recurrent_and_history_capacity_bytes\":" << 2 * 18 * 4 * (projected * linear_width + channels * 3)
              << ",\"kv_capacity_bytes\":" << 6 * 2 * 4 * kv_width * limits.context
              << ",\"state_tile_bytes\":" << model.columns * linear_width * 4
              << ",\"convolution_tile_channels\":256"
              << ",\"ddr_read_bytes\":" << read << ",\"ddr_write_bytes\":" << written
              << ",\"weight_bytes\":" << model.weight_bytes
              << ",\"ddr_allocated_bytes\":" << model.layout.size()
              << ",\"axi_reserved_bytes\":" << device.axi_objects().size()
              << ",\"dtcm_reserved_bytes\":" << device.dtcm_objects().size()
              << ",\"layout_file\":\"layout.json\",\"context\":" << limits.context
              << ",\"device\":{\"wire_version\":\"0.1\",\"v01_loadable\":false"
              << ",\"node_count\":1,\"window_count\":2,\"window_bytes\":" << limits.window_bytes
              << ",\"ddr_bytes\":" << limits.ddr_bytes
              << ",\"axi_bytes\":" << limits.pools.axi_bytes
              << ",\"dtcm_bytes\":" << limits.pools.dtcm_bytes
              << ",\"requests\":" << t.requests << ",\"replies\":" << t.replies
              << ",\"request_bytes\":" << t.request_bytes << ",\"response_bytes\":" << t.response_bytes
              << ",\"load_bytes\":" << t.load_bytes << ",\"store_bytes\":" << t.store_bytes
              << ",\"dma_locks_checked\":" << t.dma_locks_checked
              << ",\"flush_visibility_checked\":" << t.flush_checks
              << ",\"frame_replayable\":false,\"operations_file\":"
              << (trace ? "\"operations.jsonl\"" : "null") << ",\"instructions\":[";
    bool comma = false;
    for (const auto& [op, count] : t.instructions) {
        if (comma) std::cout << ',';
        comma = true;
        std::cout << "{\"op\":" << static_cast<unsigned>(op.first)
                  << ",\"fmt\":" << op.second << ",\"count\":" << count << '}';
    }
    std::cout << "],\"extension_read_bytes\":" << t.extension_reads
              << ",\"extension_write_bytes\":" << t.extension_writes << ",\"extensions\":{";
    comma = false;
    for (const auto& [name, count] : t.extensions) {
        if (comma) std::cout << ',';
        comma = true;
        std::cout << '"' << name << "\":" << count;
    }
    std::cout << "}}";
}

int checkpoints(const std::vector<bounded::Capture>& data, const bounded::Execution& session,
                const bounded::Model& model, Sources& files) {
    const Index n = session.past();
    auto usage = [&](Archive& archive, Index l) {
        const auto& stats = session.usage(l);
        archive.commits = n;
        archive.aborted = stats.aborts;
        archive.mlp = stats.mlp;
        archive.state = stats.state;
        archive.attention = stats.attention;
    };
    int code = 0;
    std::cout << ",\"parts\":[";
    for (Index l = 0; l < layer_count; ++l) {
        if (l) std::cout << ',';
        auto& image = files.at(l)->image;
        Archive archive(n, "layer-" + std::to_string(l) + "/actual.bin");
        usage(archive, l);
        Decoder decoder{image, archive, n, model.columns, {}, {}, {}};
        Vec inputs;
        for (const auto& observed : data) {
            Input x = l ? Input(observed.blocks.at(l-1).output) : Input(observed.embedding);
            inputs.insert(inputs.end(), x.begin(), x.end());
            decoder.results.push_back(observed.blocks.at(l));
        }
        decoder.compare(model.blocks.at(l).linear, image.offsets.at(0), true, inputs);
        require(image.cursor == image.offsets.size(), "missing or unused layer data");
        code = std::max(code, archive.finish());
    }
    std::cout << ',';
    auto& image = files.back()->image;
    Archive head(n, "head/actual.bin");
    usage(head, layer_count);
    Vec normalized, logits;
    for (const auto& observed : data) {
        normalized.insert(normalized.end(), observed.normalized.begin(), observed.normalized.end());
        logits.insert(logits.end(), observed.logits.begin(), observed.logits.end());
        head.factors["model.embed_tokens.weight"].push_back(observed.head_scale);
    }
    const auto norm = image.take(n*hidden), expected = image.take(n*vocabulary);
    head.put("logits", logits, expected, vocabulary);
    head.put("norm", normalized, norm, hidden);
    head.rank(logits, expected);
    require(image.cursor == image.offsets.size(), "missing or unused head data");
    code = std::max(code, head.finish());
    std::cout << "]}\n";
    return code;
}

int run_bounded(const std::vector<Index>& ids, Index columns, Index bits, Interruption fault,
                char** files, char** options) {
    bounded::Limits limits{number(options[0]), number(options[1]),
                           {number(options[2]), number(options[3])}, number(options[4])};
    const bool trace = number(options[5]) == 1;
    require(!ids.empty() && ids.size() <= limits.context, "not enough bounded context");
    const bounded::Model model(limits, bits, columns);
    std::ofstream log;
    if (trace) {
        log.exceptions(std::ios::failbit | std::ios::badbit);
        log.open("operations.jsonl");
    }
    bounded::Device device(limits, trace ? &log : nullptr);
    const bounded::Local local(device, bits);
    Sources sources;
    for (Index l = 0; l <= layer_count; ++l) {
        sources.emplace_back(std::make_unique<Source>(files[2*l], files[2*l + 1]));
        sources.back()->image.bits = bits;
        if (l != layer_count) sources.back()->image.cursor = 1;
    }
    model.bind(device, [&](Index owner, Index slot, Index bytes) {
        auto& image = sources.at(owner)->image;
        require(slot == image.cursor, "unexpected parameter slot");
        return image.packed(image.next(), bytes);
    });
    device.start();
    bounded::Execution execution(device, model, local);
    std::uint64_t aborted_bytes = 0;
    std::vector<bounded::Capture> output;
    output.reserve(ids.size());
    for (Index p = 0; p < ids.size(); ++p) {
        if (fault.position == p) {
            const auto snapshot = execution.snapshot();
            const auto start = device.totals().traffic();
            try { (void)execution.step(ids[p], fault.layer, fault.fault); }
            catch (const Injected&) { fault.fired = true; }
            require(fault.fired && execution.past() == p && device.drained() &&
                    !device.visible(model.work.logits) && execution.snapshot() == snapshot,
                    "bounded rollback invariant");
            aborted_bytes = device.totals().traffic() - start;
        }
        output.push_back(execution.step(ids[p]));
    }
    device.halt();
    if (trace) log.close();
    layout_file(model, device);
    std::cout << "{\"attempts\":" << execution.attempts() << ",\"commits\":" << execution.past()
              << ",\"aborted\":" << execution.attempts() - execution.past()
              << ",\"rollback_verified\":" << (fault.fired ? "true" : "null")
              << ",\"aborted_tensor_bytes\":" << aborted_bytes
              << ",\"embedding_read_bytes\":" << execution.embedding_bytes();
    device_report(model, device, trace);
    return checkpoints(output, execution, model, sources);
}
} // namespace
