#include "qwen_layer_io.hpp"

#include <memory>

namespace {
constexpr Index layer_count = 24;

std::vector<Index> numbers(std::string_view text) {
    std::vector<Index> result;
    while (true) {
        const auto comma = text.find(',');
        result.push_back(number(text.substr(0, comma)));
        if (comma == std::string_view::npos) return result;
        text.remove_prefix(comma + 1);
    }
}

struct Source {
    std::ifstream file;
    Image image;
    Source(const char* path, const char* offsets) : file(path, std::ios::binary) {
        require(file.is_open(), "cannot open decoder image");
        image.source = &file;
        image.offsets = numbers(offsets);
    }
};

struct Interruption {
    Index position = max_positions;
    Index layer = layer_count;
    Fault fault{};
    bool fired = false;
    bool active(Index p, Index l) const { return !fired && position == p && layer == l; }
};

// A stage has only one pending candidate. Tensor snapshots saved for
// verification never become inputs to this or any subsequent stage.
struct Stage {
    std::unique_ptr<LinearBlock> linear;
    std::unique_ptr<FullBlock> full;
    std::vector<LayerResult> results;
    Vec inputs;
    Projections mlp;
    Index aborted = 0;

    Stage(bool recurrent, Index columns, Index positions) {
        if (recurrent) linear = std::make_unique<LinearBlock>(columns);
        else full = std::make_unique<FullBlock>(positions);
        inputs.reserve(positions * hidden);
        results.reserve(positions);
    }

    Index past() const { return linear ? linear->past() : full->past(); }
    bool pending(Ticket id) const { return linear ? linear->pending(id) : full->pending(id); }
    void publish(Ticket id) {
        if (linear) linear->publish(id);
        else full->publish(id);
    }
    void cancel(Ticket id) {
        ++aborted;
        if (!pending(id)) return;
        if (linear) linear->discard(id);
        else full->discard(id);
    }
    void checkpoint(Vec& values) const {
        const auto first = linear ? linear->state() : full->keys();
        const auto second = linear ? linear->history() : full->values();
        for (auto data : {first, second}) values.insert(values.end(), data.begin(), data.end());
    }
    Traffic traffic() const { return linear ? linear->traffic() : full->traffic(); }
    Projections attention() const { return linear ? linear->projections() : full->projections(); }

    LayerResult prepare(Image& image, Input x, Fault fault, Ticket id) {
        image.cursor = 1; // skip the input checkpoint
        LayerResult result;
        read_weights(image, bool(linear), [&](const auto& w, const LayerWeights& common) {
            if constexpr (std::is_same_v<std::decay_t<decltype(w)>, LinearWeights>)
                result = layer_step(*linear, x, w, common, mlp, fault, id);
            else result = layer_step(*full, x, w, common, mlp, fault, id);
        });
        return result;
    }
};

struct Run {
    Index n, columns;
    Ticket ticket = 0;
    Interruption interruption;
    std::vector<std::unique_ptr<Source>> files;
    std::vector<std::unique_ptr<Stage>> layers;
    std::vector<LayerResult> candidates = std::vector<LayerResult>(layer_count);
    Vec normalized, outputs, head_scales;
    Projections head;
    std::uint64_t embedding_bytes = 0, replay_bytes = 0;
    Index head_aborts = 0;

    Run(Index count, Index tile, Index bits, char** args) : n(count), columns(tile) {
        require(n && n <= max_positions && tile && tile <= linear_width, "invalid stream shape");
        for (Index l = 0; l <= layer_count; ++l) {
            files.emplace_back(std::make_unique<Source>(args[2*l], args[2*l+1]));
            files.back()->image.bits = bits;
            if (l < layer_count)
                layers.emplace_back(std::make_unique<Stage>(l % 4 != 3, columns, n));
        }
        normalized.reserve(n * hidden);
        outputs.reserve(n * vocabulary);
        head_scales.reserve(n);
    }

    std::uint64_t external_bytes() const {
        std::uint64_t sum = 0;
        for (const auto& file : files) sum += file->image.bytes_read;
        for (const auto& layer : layers) {
            const auto t = layer->traffic();
            sum += t.state_read_bytes + t.state_written_bytes +
                   t.history_read_bytes + t.history_written_bytes +
                   t.kv_read_bytes + t.kv_written_bytes + t.kv_cleared_bytes;
        }
        return sum;
    }
    Vec snapshot(Index p) const {
        Vec saved;
        for (const auto& layer : layers) {
            require(layer->past() == p, "inconsistent position boundary");
            layer->checkpoint(saved);
        }
        return saved;
    }

    void attempt(Index p, Index token) {
        auto& image = files.back()->image;
        const auto begin = image.bytes_read;
        const auto embedding = image.gather(token);
        embedding_bytes += image.bytes_read - begin;
        Input x = embedding;
        const auto id = ++ticket;
        Index started = 0;
        bool scoring = false;
        Vec xnorm, row, scale;
        try {
            for (Index l = 0; l < layer_count; ++l) {
                auto& layer = *layers[l];
                require(layer.past() == p, "decoder stages out of sync");
                const bool inject = interruption.active(p, l);
                auto fault = inject ? interruption.fault : Fault{};
                const bool stop = fault.site == Fault::Site::commit;
                ++started;
                candidates[l] = layer.prepare(files[l]->image, x, stop ? Fault{} : fault, id);
                require(layer.pending(id) && layer.past() == p, "premature state publication");
                if (stop) throw Injected("after a deferred layer");
                x = candidates[l].output;
            }
            scoring = true;
            xnorm.assign(x.begin(), x.end());
            row = tied(image, xnorm, head, scale);
            if (interruption.active(p, layer_count)) throw Injected("after tied logits");
            // Validate the entire cohort first. The subsequent publication
            // consists only of changing bank selectors and logical lengths.
            for (const auto& layer : layers)
                require(layer->past() == p && layer->pending(id), "missing pending state");
        } catch (...) {
            for (Index l = 0; l < started; ++l) layers[l]->cancel(id);
            if (scoring) ++head_aborts;
            throw;
        }
        for (const auto& layer : layers) layer->publish(id);
        x = embedding;
        for (Index l = 0; l < layer_count; ++l) {
            auto& layer = *layers[l];
            layer.inputs.insert(layer.inputs.end(), x.begin(), x.end());
            layer.results.push_back(candidates[l]);
            x = candidates[l].output;
        }
        normalized.insert(normalized.end(), xnorm.begin(), xnorm.end());
        outputs.insert(outputs.end(), row.begin(), row.end());
        head_scales.insert(head_scales.end(), scale.begin(), scale.end());
    }

    void evaluate(const std::vector<Index>& tokens) {
        for (Index p = 0; p < n; ++p) {
            if (p == interruption.position) {
                const auto before = snapshot(p);
                const auto start = external_bytes();
                try { attempt(p, tokens.at(p)); }
                catch (const Injected&) { interruption.fired = true; }
                require(interruption.fired, "unreached interruption");
                for (const auto& layer : layers)
                    require(!layer->pending(ticket), "uncancelled candidate");
                verify_abort(before, snapshot(p), p, p);
                replay_bytes = external_bytes() - start;
            }
            attempt(p, tokens.at(p));
        }
        for (const auto& layer : layers) require(layer->past() == n, "incomplete decoder step");
    }

    int report() {
        // Freeze traffic before reading any reference. These are logical
        // tensor transfers, excluding trace capture and verification I/O.
        const auto total_bytes = external_bytes();
        std::uint64_t input_bytes = 0, state_capacity = 0, kv_capacity = 0;
        for (const auto& source : files) input_bytes += source->image.bytes_read;
        for (const auto& layer : layers) {
            if (layer->linear)
                state_capacity += 2ull * (layer->linear->state().size_bytes() +
                                          layer->linear->history().size_bytes());
            else
                kv_capacity += layer->full->keys().size_bytes() + layer->full->values().size_bytes();
        }
        const auto aborted = interruption.fired;
        std::cout << "{\"attempts\":" << ticket << ",\"commits\":" << n
                  << ",\"aborted\":" << (ticket - n)
                  << ",\"rollback_verified\":" << (aborted ? "true" : "null")
                  << ",\"external_tensor_bytes\":" << total_bytes
                  << ",\"aborted_tensor_bytes\":" << replay_bytes
                  << ",\"weight_read_bytes\":" << input_bytes
                  << ",\"embedding_read_bytes\":" << embedding_bytes
                  << ",\"recurrent_and_history_capacity_bytes\":" << state_capacity
                  << ",\"kv_capacity_bytes\":" << kv_capacity
                  << ",\"state_tile_bytes\":" << columns * linear_width * 4
                  << ",\"convolution_tile_channels\":256,\"parts\":[";
        int code = 0;
        for (Index l = 0; l < layer_count; ++l) {
            if (l) std::cout << ',';
            auto& layer = *layers[l];
            auto& source = files[l]->image;
            Archive part(n, "layer-" + std::to_string(l) + "/actual.bin");
            part.commits = layer.past();
            part.aborted = layer.aborted;
            part.mlp = layer.mlp;
            part.state = layer.traffic();
            part.attention = layer.attention();
            Decoder decoder{source, part, n, columns, {}, {}, std::move(layer.results)};
            decoder.compare(bool(layer.linear), source.offsets.at(0), true, layer.inputs);
            require(source.cursor == source.offsets.size(), "unused layer offsets");
            code = std::max(code, part.finish());
        }
        std::cout << ',';
        auto& image = files.back()->image;
        Archive part(n, "head/actual.bin");
        part.commits = n;
        part.aborted = head_aborts;
        part.attention = head;
        if (!head_scales.empty()) part.factors["model.embed_tokens.weight"] = std::move(head_scales);
        const auto norm = image.take(n * hidden), expected = image.take(n * vocabulary);
        part.put("logits", outputs, expected, vocabulary);
        part.put("norm", normalized, norm, hidden);
        part.rank(outputs, expected);
        require(image.cursor == image.offsets.size(), "unused head offsets");
        code = std::max(code, part.finish());
        std::cout << "]}\n";
        return code;
    }
};
} // namespace

#include "qwen_bounded_io.hpp"

int main(int argc, char** argv) {
    try {
        constexpr int common = 7 + 2 * (layer_count + 1);
        const bool grouped = (argc == common + 7 || argc == common + 10) &&
                             std::string_view(argv[argc - 1]) == "group";
        const int count = argc - static_cast<int>(grouped);
        require(count == common || count == common + 6 || count == common + 9, "use siant-qwen-layer --help");
        const auto ids = numbers(argv[1]);
        Interruption target;
        if (std::string_view(argv[3]) != "-") {
            target.position = number(argv[3]);
            target.layer = number(argv[4]);
            const std::string_view site = argv[5];
            require(target.position < ids.size() && target.layer <= layer_count, "interruption out of range");
            if (site == "commit") target.fault.site = Fault::Site::commit;
            else if (target.layer < layer_count && target.layer % 4 != 3 && site == "history")
                target.fault.site = Fault::Site::history;
            else if (target.layer < layer_count && target.layer % 4 != 3 && site.starts_with("tile-"))
                target.fault = {Fault::Site::tile, number(site.substr(5))};
            else throw std::invalid_argument("invalid interruption");
        }
        if (argc > common)
            return run_bounded(ids, number(argv[2]), precision(argv[6]), target, argv + 7, argv + common,
                               count == common + 9 ? argv + common + 6 : nullptr, grouped);
        Run run(static_cast<Index>(ids.size()), number(argv[2]), precision(argv[6]), argv + 7);
        run.interruption = target;
        run.evaluate(ids);
        return run.report();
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
