#include "qwen_report.hpp"

namespace {
void values(Input x) {
    std::cout << std::setprecision(std::numeric_limits<float>::max_digits10) << '[';
    for (std::size_t i = 0; i < x.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << x[i];
    }
    std::cout << ']' << std::setprecision(std::numeric_limits<double>::max_digits10);
}

struct Job {
    bool linear;
    Index positions, columns;
    Fault fault;
    std::optional<Index> inject;
    std::vector<Result> results;
    Traffic stats;
    bool recovered = false;

    Job(bool is_linear, Index count, Index tile, std::string_view when, std::string_view site)
        : linear(is_linear), positions(count), columns(tile) {
        if (!count || count > max_positions || tile > linear_width || !tile)
            throw std::invalid_argument("invalid experiment shape");
        if (when != "-") {
            inject = number(when);
            if (*inject >= count) throw std::invalid_argument("fault position out of range");
            if (site == "commit") fault.site = Fault::Site::commit;
            else if (linear && site == "history") fault.site = Fault::Site::history;
            else if (linear && site.starts_with("tile-"))
                fault = {Fault::Site::tile, number(site.substr(5))};
            else throw std::invalid_argument("invalid fault site");
        }
        results.reserve(count);
    }

    void run_linear(Input hidden_states) {
        auto qkv = tensor(channels * hidden), z = tensor(projected * hidden);
        auto a = tensor(linear_heads * hidden), b = tensor(linear_heads * hidden);
        auto conv = tensor(channels * 4), bias = tensor(linear_heads), log = tensor(linear_heads);
        auto gain = tensor(linear_width), projection = tensor(hidden * projected);
        LinearWeights weights{qkv, z, a, b, conv, bias, log, gain, projection};
        LinearBlock block(columns);
        for (Index p = 0; p < positions; ++p) {
            auto in = hidden_states.subspan(p * hidden, hidden);
            if (inject == p) {
                // Snapshots are verification-only. The block never receives
                // them and retry reads the original committed bank.
                Vec state(block.state().begin(), block.state().end());
                Vec history(block.history().begin(), block.history().end());
                try { (void)block.step(in, weights, fault); }
                catch (const Injected&) { recovered = true; }
                if (!recovered) throw std::logic_error("fault site was not reached");
                verify_abort(state, block.state(), p, block.past());
                verify_abort(history, block.history(), p, block.past());
            }
            results.push_back(block.step(in, weights));
        }
        stats = block.traffic();
    }

    void run_full(Input hidden_states) {
        auto qg = tensor(2 * projected * hidden), k = tensor(kv_width * hidden), v = tensor(kv_width * hidden);
        auto q_gain = tensor(full_width), k_gain = tensor(full_width);
        auto projection = tensor(hidden * projected);
        FullWeights weights{qg, k, v, q_gain, k_gain, projection};
        FullBlock block(positions);
        for (Index p = 0; p < positions; ++p) {
            auto in = hidden_states.subspan(p * hidden, hidden);
            if (inject == p) {
                Vec keys(block.keys().begin(), block.keys().end());
                Vec vals(block.values().begin(), block.values().end());
                try { (void)block.step(in, weights, true); }
                catch (const Injected&) { recovered = true; }
                if (!recovered) throw std::logic_error("fault site was not reached");
                verify_abort(keys, block.keys(), p, block.past());
                verify_abort(vals, block.values(), p, block.past());
                ++stats.aborted;
            }
            results.push_back(block.step(in, weights));
        }
        stats.commits = block.past();
    }

    int compare() const {
        // Expected tensors are read only after inference is complete.
        const auto heads = tensor(positions * projected);
        const auto expected = tensor(positions * hidden);
        if (std::cin.peek() != EOF) throw std::invalid_argument("trailing attention input");
        Comparison all, heads_only, projections;
        std::cout << std::setprecision(std::numeric_limits<double>::max_digits10);
        std::cout << "{\"steps\":[";
        for (Index p = 0; p < positions; ++p) {
            Comparison step;
            const auto& actual = results[p];
            auto check = [&](std::string_view role, Input got, Input oracle, Index width, Comparison& part) {
                for (Index i = 0; i < got.size(); ++i) {
                    const double value = oracle[i];
                    Point point{role, p, i, width, got[i], oracle[i],
                                std::abs(double(got[i]) - value), atol + rtol * std::abs(value)};
                    part.add(point);
                    step.add(point);
                    all.add(point);
                }
            };
            check("heads", actual.heads, Input(heads).subspan(p * projected, projected),
                  linear ? linear_width : full_width, heads_only);
            check("output", actual.output, Input(expected).subspan(p * hidden, hidden), 0, projections);
            if (p) std::cout << ",\n";
            std::cout << "{\"position\":" << p << ",\"heads\":";
            values(actual.heads);
            std::cout << ",\"output\":";
            values(actual.output);
            std::cout << ',';
            step.fields();
            std::cout << '}';
        }
        std::cout << "],\"status\":\"" << (all.mismatches ? "MISMATCH" : "OK")
                  << "\",\"numeric_checked\":true,\"numeric_valid\":"
                  << (all.mismatches ? "false" : "true")
                  << ",\"atol\":" << atol << ",\"rtol\":" << rtol << ',';
        all.fields();
        std::cout << ",\"comparisons\":{\"heads\":{";
        heads_only.fields();
        std::cout << "},\"output\":{";
        projections.fields();
        std::cout << "}},\"commits\":" << stats.commits << ",\"aborted\":" << stats.aborted
                  << ",\"rollback_verified\":" << (recovered ? "true" : "null")
                  << ",\"tile_transfers\":" << stats.tiles
                  << ",\"state_tile_bytes\":" << (linear ? columns * linear_width * 4 : 0)
                  << ",\"state_bank_bytes\":" << (linear ? projected * linear_width * 4 : 0)
                  << ",\"history_bank_bytes\":" << (linear ? 3 * channels * 4 : 0)
                  << ",\"versions\":" << (linear ? 2 : 0)
                  << ",\"kv_capacity_bytes\":" << (linear ? 0 : 2 * positions * kv_width * 4)
                  << ",\"state_read_bytes\":" << stats.state_read_bytes
                  << ",\"state_write_bytes\":" << stats.state_written_bytes
                  << ",\"history_read_bytes\":" << stats.history_read_bytes
                  << ",\"history_write_bytes\":" << stats.history_written_bytes << "}\n";
        return all.mismatches ? 4 : 0;
    }
};
} // namespace

int main(int argc, char** argv) {
    try {
#ifdef _WIN32
        _setmode(_fileno(stdin), _O_BINARY);
#endif
        std::ios::sync_with_stdio(false);
        if (argc != 6) throw std::invalid_argument("use siant-qwen-attention --help");
        const std::string_view layer = argv[1];
        if (layer != "linear_attention" && layer != "full_attention")
            throw std::invalid_argument("unknown attention type");
        Job job(layer == "linear_attention", number(argv[2]), number(argv[3]), argv[4], argv[5]);
        const auto input = tensor(job.positions * hidden);
        if (job.linear) job.run_linear(input);
        else job.run_full(input);
        return job.compare();
    } catch (const std::invalid_argument& e) {
        std::cerr << e.what() << '\n';
        return 2;
    } catch (const std::domain_error& e) {
        std::cerr << e.what() << '\n';
        return 3;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 5;
    }
}
