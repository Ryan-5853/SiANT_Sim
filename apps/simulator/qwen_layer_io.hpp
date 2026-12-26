#pragma once
#include "qwen_report.hpp"
#include "siant/experimental/qwen_layer.hpp"

#include <fstream>
#include <map>
#include <type_traits>

namespace {
void require(bool valid, const char* what) {
    if (!valid) throw std::invalid_argument(what);
}

// The launcher validates a contiguous little-endian tensor table and
// passes only offsets. stdin remains the same open regular file whose
// size and digest it checked. No reference values enter a layer kernel.
Index precision(std::string_view option) {
    if (option == "f32") return 32;
    if (option == "w8a8") return 8;
    if (option == "w4a8") return 4;
    throw std::invalid_argument("invalid matrix precision");
}

struct StoredMatrix {
    Index bits;
    Vec data;
    std::vector<std::uint8_t> codes;
    operator Matrix() const {
        return bits == 32 ? Matrix(data) : Matrix(bits, codes, data);
    }
};

struct Image {
    Index bits = 32;
    std::vector<Index> offsets;
    std::istream* source = &std::cin;
    std::uint64_t bytes_read = 0;
    Index cursor = 0;
    Index next() {
        if (cursor >= offsets.size()) throw std::invalid_argument("missing tensor offset");
        return offsets[cursor++];
    }
    Vec read(Index offset, Index count) {
        source->seekg(offset);
        bytes_read += count * 4ull;
        return tensor(count, *source);
    }
    std::vector<std::uint8_t> packed(Index offset, Index count) {
        std::vector<std::uint8_t> codes(count);
        source->seekg(offset);
        require(bool(source->read(reinterpret_cast<char*>(codes.data()), count)), "truncated codes");
        bytes_read += count;
        return codes;
    }
    StoredMatrix matrix(Index rows, Index columns) {
        if (bits == 32) return {32, take(rows * columns), {}};
        auto codes = packed(next(), rows * columns * bits / 8);
        return {bits, take(rows), std::move(codes)};
    }
    Vec gather(Index token) {
        require(token < vocabulary, "input ID outside the vocabulary");
        const Index base = offsets.at(0);
        if (bits == 32) return read(base + 4 * hidden * token, hidden);
        // W4A8 also uses an I8 tied embedding. Input gathers never
        // quantize the retrieved vector again before the first layer.
        const auto codes = packed(base + hidden * token, hidden);
        const auto scale = read(offsets.at(1) + 4 * token, 1);
        Vec x(hidden);
        embedding(x, codes, scale.front());
        return x;
    }
    Vec take(Index count) { return read(next(), count); }
};

// Normalize and score one position or the entire prefix. The weight
// tile is shared across the requested positions. Each I8 activation is
// calculated once for the complete vocabulary, never per row tile.
Vec tied(Image& image, Output x, Projections& traffic, Vec& factors) {
    const auto count = static_cast<Index>(x.size() / hidden);
    image.cursor = 0;
    const auto base = image.next();
    const bool coded = image.bits != 32;
    const auto scale = coded ? image.next() : 0;
    const auto gain = image.take(hidden);
    std::vector<Activation> activations;
    for (Index p = 0; p < count; ++p) {
        auto input = x.subspan(p * hidden, hidden);
        final_norm(input, gain);
        if (coded) {
            activations.emplace_back(input);
            factors.push_back(activations.back().scale);
        }
    }
    Vec result(count * vocabulary);
    const Index rows = coded ? 64 : 16;
    static_assert(vocabulary % 64 == 0);
    for (Index first = 0; first < vocabulary; first += rows) {
        auto output = [&](Index p) {
            return Output(result).subspan(p * vocabulary + first, rows);
        };
        if (coded) {
            const auto tile = image.packed(base + first * hidden, rows * hidden);
            const auto gains = image.read(scale + first * 4, rows);
            for (Index p = 0; p < count; ++p)
                logits(output(p), Matrix(8, tile, gains), activations[p], traffic);
        } else {
            const auto tile = image.read(base + 4 * first * hidden, rows * hidden);
            for (Index p = 0; p < count; ++p)
                logits(output(p), tile, x.subspan(p * hidden, hidden), traffic);
        }
    }
    return result;
}

Vec prior(const char* path, Index positions) {
    std::ifstream file(path, std::ios::binary);
    Vec data(positions * hidden);
    auto* bytes = reinterpret_cast<char*>(data.data());
    require(bool(file.read(bytes, static_cast<std::streamsize>(data.size() * 4))),
            "missing previous layer activations");
    if constexpr (std::endian::native != std::endian::little)
        for (std::size_t i = 0; i < data.size(); ++i)
            std::reverse(bytes + i * 4, bytes + i * 4 + 4);
    require(std::all_of(data.begin(), data.end(), [](float v) { return std::isfinite(v); }),
            "nonfinite previous output");
    return data;
}

struct Archive {
    struct Field {
        Index offset, width;
        Comparison score;
        std::vector<std::optional<Point>> first;
    };
    const Index positions;
    std::ofstream file;
    std::map<std::string_view, Field> fields;
    std::map<std::string_view, Vec> factors;
    std::vector<Comparison> steps;
    Comparison total;
    std::vector<Index> predicted, expected;
    Projections attention, mlp;
    Index commits = 0, aborted = 0;
    Traffic state;
    Index bytes = 0;

    explicit Archive(Index count, const std::string& path = "actual.bin")
        : positions(count), steps(count) {
        file.exceptions(std::ios::failbit | std::ios::badbit);
        file.open(path, std::ios::binary);
    }

    void put(std::string_view name, Input values, Input oracle, Index width, Index head_size = 0) {
        require(values.size() == positions * width && oracle.size() == values.size(),
                "invalid comparison shape");
        auto [it, ok] = fields.emplace(name, Field{bytes, width, {}, {}});
        require(ok, "duplicate result");
        auto& score = it->second.score;
        it->second.first.resize(positions);
        if constexpr (std::endian::native == std::endian::little)
            file.write(reinterpret_cast<const char*>(values.data()),
                       static_cast<std::streamsize>(values.size_bytes()));
        else {
            for (float value : values) {
                auto data = std::bit_cast<std::array<char, 4>>(value);
                std::reverse(data.begin(), data.end());
                file.write(data.data(), 4);
            }
        }
        bytes += static_cast<Index>(values.size_bytes());
        for (Index p = 0; p < positions; ++p) {
            for (Index j = 0; j < width; ++j) {
                const auto i = p * width + j;
                const double ref = oracle[i];
                const Point point{name, p, j, head_size, values[i], oracle[i],
                                  std::abs(double(values[i]) - ref), atol + rtol * std::abs(ref)};
                if (point.error > point.limit && !it->second.first[p]) it->second.first[p] = point;
                score.add(point);
                steps[p].add(point);
                total.add(point);
            }
        }
    }

    void rank(Input got, Input ref) {
        auto best = [](Input row) {
            return static_cast<Index>(std::max_element(row.begin(), row.end()) - row.begin());
        };
        for (Index p = 0; p < positions; ++p) {
            predicted.push_back(best(got.subspan(p * vocabulary, vocabulary)));
            expected.push_back(best(ref.subspan(p * vocabulary, vocabulary)));
        }
    }

    void projection_scales(const std::vector<LayerResult>& results, bool linear) {
        auto append = [&](std::string_view name, Index index, bool mlp) {
            auto& scale = factors[name];
            for (const auto& r : results)
                scale.push_back(mlp ? r.scales.at(index) : r.attention.scales.at(index));
        };
        if (linear) {
            append("linear_attn.in_proj_qkv.weight", 0, false);
            append("linear_attn.in_proj_z.weight", 1, false);
            append("linear_attn.in_proj_a.weight", 2, false);
            append("linear_attn.in_proj_b.weight", 3, false);
            append("linear_attn.out_proj.weight", 4, false);
        } else {
            append("self_attn.q_proj.weight", 0, false);
            append("self_attn.k_proj.weight", 1, false);
            append("self_attn.v_proj.weight", 2, false);
            append("self_attn.o_proj.weight", 3, false);
        }
        append("mlp.gate_proj.weight", 0, true);
        append("mlp.up_proj.weight", 1, true);
        append("mlp.down_proj.weight", 2, true);
    }

    void print_scales() const {
        std::cout << ",\"activation_scales\":{";
        bool comma = false;
        for (const auto& [name, entries] : factors) {
            require(entries.size() == positions, "incomplete activation scales");
            if (comma) std::cout << ',';
            comma = true;
            std::cout << '"' << name << "\":[";
            for (Index p = 0; p < positions; ++p) {
                if (p) std::cout << ',';
                std::cout << entries[p];
            }
            std::cout << ']';
        }
        std::cout << '}';
    }

    int finish() {
        file.close();
        // actual.bin places the final output first for direct chaining.
        // Diagnostic order follows execution instead of physical order.
        total.first.reset();
        for (Index p = 0; p < positions; ++p) {
            steps[p].first.reset();
            for (std::string_view key : {"input", "hidden_states", "heads", "attention", "residual",
                                         "post_norm", "product", "output", "norm", "logits"}) {
                const auto it = fields.find(key);
                if (it == fields.end()) continue;
                const auto& first = it->second.first[p];
                if (!first) continue;
                steps[p].first = first;
                if (!total.first) total.first = first;
                break;
            }
        }
        const bool valid = !total.mismatches && predicted == expected;
        std::cout << std::setprecision(std::numeric_limits<double>::max_digits10)
                  << "{\"status\":\"" << (valid ? "OK" : "MISMATCH")
                  << "\",\"numeric_checked\":true,\"numeric_valid\":" << (valid ? "true" : "false")
                  << ",\"atol\":" << atol << ",\"rtol\":" << rtol << ',';
        total.fields();
        print_scales();
        std::cout << ",\"projection_weight_bytes\":" << attention.weight_bytes + mlp.weight_bytes
                  << ",\"projection_scale_bytes\":" << attention.scale_bytes + mlp.scale_bytes;
        std::cout << ",\"commits\":" << commits << ",\"aborted\":" << aborted
                  << ",\"rollback_verified\":" << (aborted ? "true" : "null")
                  << ",\"projection_macs\":" << attention.macs + mlp.macs
                  << ",\"projection_tiles\":" << attention.tiles + mlp.tiles
                  << ",\"max_projection_tile_bytes\":" << std::max(attention.maximum_bytes, mlp.maximum_bytes)
                  << ",\"projection_operand_peak_bytes\":"
                  << std::max(attention.operand_peak_bytes, mlp.operand_peak_bytes)
                  << ",\"kv_read_bytes\":" << state.kv_read_bytes
                  << ",\"kv_write_bytes\":" << state.kv_written_bytes
                  << ",\"kv_clear_bytes\":" << state.kv_cleared_bytes
                  << ",\"state_read_bytes\":" << state.state_read_bytes
                  << ",\"state_write_bytes\":" << state.state_written_bytes
                  << ",\"history_read_bytes\":" << state.history_read_bytes
                  << ",\"history_write_bytes\":" << state.history_written_bytes
                  << ",\"tile_transfers\":" << state.tiles
                  << ",\"actual_bytes\":" << bytes << ",\"comparisons\":{";
        bool comma = false;
        for (const auto& [key, field] : fields) {
            if (comma) std::cout << ',';
            comma = true;
            std::cout << '"' << key << "\":{\"offset\":" << field.offset
                      << ",\"shape\":[" << positions << ',' << field.width << "],\"dtype\":\"f32\",";
            field.score.fields();
            std::cout << '}';
        }
        std::cout << "},\"steps\":[";
        for (Index p = 0; p < positions; ++p) {
            if (p) std::cout << ',';
            std::cout << "{\"position\":" << p << ',';
            if (!predicted.empty())
                std::cout << "\"top1\":" << predicted[p] << ",\"expected_top1\":" << expected[p] << ',';
            steps[p].fields();
            std::cout << '}';
        }
        std::cout << "]}\n";
        return valid ? 0 : 4;
    }
};

template<class Run>
void read_weights(Image& image, bool linear, Run run) {
    const auto gain = image.take(hidden), post = image.take(hidden);
    const auto gate = image.matrix(intermediate, hidden), up = image.matrix(intermediate, hidden);
    const auto down = image.matrix(hidden, intermediate);
    LayerWeights weights{gain, post, gate, up, down};
    if (linear) {
        const auto qkv = image.matrix(channels, hidden), z = image.matrix(projected, hidden);
        const auto a = image.matrix(linear_heads, hidden), b = image.matrix(linear_heads, hidden);
        const auto conv = image.take(channels * 4), bias = image.take(linear_heads);
        const auto log = image.take(linear_heads), norm = image.take(linear_width);
        const auto proj = image.matrix(hidden, projected);
        run(LinearWeights{qkv, z, a, b, conv, bias, log, norm, proj}, weights);
    } else {
        const auto qg = image.matrix(2 * projected, hidden), k = image.matrix(kv_width, hidden);
        const auto v = image.matrix(kv_width, hidden);
        const auto qn = image.take(full_width);
        const auto kn = image.take(full_width);
        const auto proj = image.matrix(hidden, projected);
        run(FullWeights{qg, k, v, qn, kn, proj}, weights);
    }
}

struct Decoder {
    Image& image;
    Archive& archive;
    Index positions, columns;
    std::optional<Index> abort;
    Fault fault;
    std::vector<LayerResult> results;

    template<class Block, class Weights>
    void compute(Block& block, const Weights& a, const LayerWeights& mlp, Input input) {
        auto old = [&]() -> Input {
            if constexpr (std::is_same_v<Block, LinearBlock>) return block.state();
            else return block.keys();
        };
        auto history = [&]() -> Input {
            if constexpr (std::is_same_v<Block, LinearBlock>) return block.history();
            else return block.values();
        };
        results.reserve(positions);
        for (Index p = 0; p < positions; ++p) {
            auto x = input.subspan(p * hidden, hidden);
            if (abort == p) {
                const Vec snapshot(old().begin(), old().end());
                const Vec samples(history().begin(), history().end());
                try { (void)layer_step(block, x, a, mlp, archive.mlp, fault); }
                catch (const Injected&) { ++archive.aborted; }
                require(archive.aborted == 1, "injection was not reached");
                verify_abort(snapshot, old(), p, block.past());
                verify_abort(samples, history(), p, block.past());
            }
            results.push_back(layer_step(block, x, a, mlp, archive.mlp));
        }
        archive.commits = block.past();
        archive.attention = block.projections();
    }

    void layer(bool linear, const char* previous) {
        const auto source = image.next();
        const bool chained = std::string_view(previous) != "-";
        const auto x = chained ? prior(previous, positions) : image.read(source, positions * hidden);
        read_weights(image, linear, [&](const auto& a, const LayerWeights& weights) {
            using Block = std::conditional_t<std::is_same_v<std::decay_t<decltype(a)>, LinearWeights>,
                                             LinearBlock, FullBlock>;
            Block block(linear ? columns : positions);
            compute(block, a, weights, x);
            archive.state = block.traffic();
        });
        compare(linear, source, chained, x);
    }

    void compare(bool linear, Index source, bool chained, Input x) {
        if (image.bits != 32) archive.projection_scales(results, linear);
        // No comparison tensor was read before the final position committed.
        auto score = [&](std::string_view name, auto get, Index head = 0) {
            const auto width = static_cast<Index>(get(results.front()).size());
            Vec data;
            data.reserve(positions * width);
            for (const auto& result : results) {
                Input row = get(result);
                data.insert(data.end(), row.begin(), row.end());
            }
            archive.put(name, data, image.take(positions * width), width, head);
        };
        score("output", [](const LayerResult& r) -> Input { return r.output; });
        if (chained) archive.put("input", x, image.read(source, positions * hidden), hidden);
        score("hidden_states", [](const LayerResult& r) -> Input { return r.hidden_states; });
        score("heads", [](const LayerResult& r) -> Input { return r.attention.heads; },
              linear ? linear_width : full_width);
        score("attention", [](const LayerResult& r) -> Input { return r.attention.output; });
        score("residual", [](const LayerResult& r) -> Input { return r.residual; });
        score("post_norm", [](const LayerResult& r) -> Input { return r.post_norm; });
        score("product", [](const LayerResult& r) -> Input { return r.product; });
    }

    void head(const char* previous) {
        auto x = prior(previous, positions);
        Vec factors;
        const auto scores = tied(image, x, archive.attention, factors);
        if (!factors.empty()) archive.factors["model.embed_tokens.weight"] = std::move(factors);
        archive.commits = positions;
        const auto ref_norm = image.take(positions * hidden), ref = image.take(positions * vocabulary);
        archive.put("logits", scores, ref, vocabulary);
        archive.put("norm", x, ref_norm, hidden);
        archive.rank(scores, ref);
    }
};
} // namespace
