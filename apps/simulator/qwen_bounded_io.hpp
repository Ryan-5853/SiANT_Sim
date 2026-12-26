#pragma once
#include "siant/experimental/qwen_execute.hpp"
#include "siant/dot.hpp"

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

// Only the published DDR logits are visible to the host sampler. The
// decoder never consumes a diagnostic capture or an oracle token.
struct Greedy {
    Index maximum, eos;
    std::vector<Index> generated, top;
    std::ofstream raw;
    bool stopped = false, save_logits = false;

    Greedy(char** args, Index remaining)
        : maximum(number(args[0])), eos(number(args[1])) {
        require(maximum <= remaining + 1 && eos <= vocabulary, "generation exceeds context or vocabulary");
        const Index save = number(args[2]);
        require(save <= 1, "invalid save-logits flag");
        save_logits = save != 0;
    }
    void sample(siant::View row, Index prompt, std::vector<Index>& input) {
        require(row.size() == vocabulary * 4 && !stopped, "invalid sampler state");
        Index best = 0;
        auto peak = -std::numeric_limits<float>::infinity();
        for (Index i = 0; i < vocabulary; ++i) {
            const auto value = siant::read_f32(row, i);
            if (!std::isfinite(value)) throw std::domain_error("non-finite logits");
            if (value > peak) {
                peak = value;
                best = i;
            }
        }
        if (save_logits) {
            if (!raw.is_open()) {
                // Do not publish a fragment on a capacity failure or an interrupted prefix.
                raw.exceptions(std::ios::failbit | std::ios::badbit);
                raw.open("logits.partial", std::ios::binary);
            }
            raw.write(reinterpret_cast<const char*>(row.data()), static_cast<std::streamsize>(row.size()));
        }
        top.push_back(best);
        if (top.size() < prompt || !maximum) return;
        generated.push_back(best);
        stopped = best == eos || generated.size() == maximum;
        if (!stopped) input.push_back(best);
    }
    void finish(const std::vector<Index>& input, const bounded::Execution& execution) {
        if (raw.is_open()) raw.close();
        require(input.size() == top.size() && top.size() == execution.past() &&
                (!maximum || stopped), "incomplete generation");
        auto list = [](const char* key, const std::vector<Index>& data) {
            std::cout << ",\"" << key << "\":[";
            for (std::size_t i = 0; i < data.size(); ++i) {
                if (i) std::cout << ',';
                std::cout << data[i];
            }
            std::cout << ']';
        };
        list("input_ids", input);
        list("generated_ids", generated);
        list("top1", top);
        const char* reason = !maximum ? "prefill_only" :
                             generated.back() == eos ? "eos" : "max_new_tokens";
        std::uint64_t macs = 0, tiles = 0;
        for (Index l = 0; l <= layer_count; ++l) {
            const auto& usage = execution.usage(l);
            macs += usage.attention.macs + usage.mlp.macs;
            tiles += usage.attention.tiles + usage.mlp.tiles;
        }
        std::cout << ",\"positions\":" << execution.past()
                  << ",\"projection_macs\":" << macs << ",\"projection_tiles\":" << tiles
                  << ",\"stop_reason\":\"" << reason << "\",\"host_logits_read_bytes\":"
                  << std::uint64_t{execution.past()} * vocabulary * 4 << "}\n";
    }
};

int run_bounded(const std::vector<Index>& ids, Index columns, Index bits, Interruption fault,
                char** files, char** options, char** generation, bool grouped) {
    bounded::Limits limits{number(options[0]), number(options[1]),
                           {number(options[2]), number(options[3])}, number(options[4])};
    const bool trace = number(options[5]) == 1;
    require(!ids.empty() && ids.size() <= limits.context, "not enough bounded context");
    const auto prompt = static_cast<Index>(ids.size());
    auto input = ids;
    std::optional<Greedy> greedy;
    if (generation) greedy.emplace(generation, limits.context - prompt);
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
    const auto policy = grouped ? bounded::ProjectionPolicy::group : bounded::ProjectionPolicy::tile;
    bounded::Execution execution(device, model, local, !greedy, policy);
    std::uint64_t aborted_bytes = 0;
    std::vector<bounded::Capture> output;
    if (!greedy) output.reserve(input.size());
    for (Index p = 0; p < input.size(); ++p) {
        if (fault.position == p) {
            const auto snapshot = execution.snapshot();
            const auto start = device.totals().traffic();
            try { (void)execution.step(input[p], fault.layer, fault.fault); }
            catch (const Injected&) { fault.fired = true; }
            require(fault.fired && execution.past() == p && device.drained() &&
                    !device.visible(model.work.logits) && execution.snapshot() == snapshot,
                    "bounded rollback invariant");
            aborted_bytes = device.totals().traffic() - start;
        }
        auto observed = execution.step(input[p]);
        if (greedy) greedy->sample(device.observe(model.work.logits), prompt, input);
        else output.push_back(std::move(observed));
    }
    device.halt();
    if (trace) log.close();
    layout_file(model, device);
    std::cout << "{\"attempts\":" << execution.attempts() << ",\"commits\":" << execution.past()
              << ",\"aborted\":" << execution.attempts() - execution.past()
              << ",\"rollback_verified\":" << (fault.fired ? "true" : "null")
              << ",\"aborted_tensor_bytes\":" << aborted_bytes
              << ",\"embedding_read_bytes\":" << execution.embedding_bytes()
              << ",\"projection\":\"" << (grouped ? "group" : "tile") << "\""
              << ",\"projection_groups\":" << execution.projection_groups()
              << ",\"max_projection_group_rows\":" << execution.max_group_rows();
    device_report(model, device, trace);
    if (greedy) {
        greedy->finish(input, execution);
        return 0;
    }
    return checkpoints(output, execution, model, sources);
}
} // namespace
