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
struct Image {
    std::vector<Index> offsets;
    Index cursor = 0;
    Index next() {
        if (cursor >= offsets.size()) throw std::invalid_argument("missing tensor offset");
        return offsets[cursor++];
    }
    Vec read(Index offset, Index count) const {
        std::cin.seekg(offset);
        return tensor(count);
    }
    Vec take(Index count) { return read(next(), count); }
};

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
    std::vector<Comparison> steps;
    Comparison total;
    std::vector<Index> predicted, expected;
    Projections attention, mlp;
    Index commits = 0, aborted = 0;
    Traffic state;
    Index bytes = 0;

    explicit Archive(Index count) : positions(count), steps(count) {
        file.exceptions(std::ios::failbit | std::ios::badbit);
        file.open("actual.bin", std::ios::binary);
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
        std::cout << ",\"commits\":" << commits << ",\"aborted\":" << aborted
                  << ",\"rollback_verified\":" << (aborted ? "true" : "null")
                  << ",\"projection_macs\":" << attention.macs + mlp.macs
                  << ",\"projection_tiles\":" << attention.tiles + mlp.tiles
                  << ",\"max_projection_tile_bytes\":" << std::max(attention.maximum_bytes, mlp.maximum_bytes)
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
        const auto gain = image.take(hidden), post = image.take(hidden);
        const auto gate = image.take(intermediate * hidden), up = image.take(intermediate * hidden);
        const auto down = image.take(hidden * intermediate);
        LayerWeights weights{gain, post, gate, up, down};
        if (linear) {
            const auto qkv = image.take(channels * hidden), z = image.take(projected * hidden);
            const auto a = image.take(linear_heads * hidden), b = image.take(linear_heads * hidden);
            const auto conv = image.take(channels * 4), bias = image.take(linear_heads);
            const auto log = image.take(linear_heads), norm = image.take(linear_width);
            const auto proj = image.take(hidden * projected);
            LinearBlock block(columns);
            compute(block, LinearWeights{qkv, z, a, b, conv, bias, log, norm, proj}, weights, x);
            archive.state = block.traffic();
        } else {
            const auto qg = image.take(2 * projected * hidden), k = image.take(kv_width * hidden);
            const auto v = image.take(kv_width * hidden), qn = image.take(full_width);
            const auto kn = image.take(full_width), proj = image.take(hidden * projected);
            FullBlock block(positions);
            compute(block, FullWeights{qg, k, v, qn, kn, proj}, weights, x);
        }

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
        const auto base = image.next();
        const auto gain = image.take(hidden);
        for (Index p = 0; p < positions; ++p)
            final_norm(Output(x).subspan(p * hidden, hidden), gain);

        // Read the tied matrix once, in 64 KiB tiles. All rows for all
        // positions are evaluated, including non-token padding entries.
        Vec scores(positions * vocabulary);
        constexpr Index rows = 16;
        static_assert(vocabulary % rows == 0);
        std::cin.seekg(base);
        for (Index start = 0; start < vocabulary; start += rows) {
            const auto tile = tensor(rows * hidden);
            for (Index p = 0; p < positions; ++p)
                logits(Output(scores).subspan(p * vocabulary + start, rows), tile,
                       Input(x).subspan(p * hidden, hidden), archive.attention);
        }
        archive.commits = positions;
        const auto ref_norm = image.take(positions * hidden), ref = image.take(positions * vocabulary);
        archive.put("logits", scores, ref, vocabulary);
        archive.put("norm", x, ref_norm, hidden);
        archive.rank(scores, ref);
    }
};
} // namespace

int main(int argc, char** argv) {
    try {
#ifdef _WIN32
        _setmode(_fileno(stdin), _O_BINARY);
#endif
        std::ios::sync_with_stdio(false);
        require(argc >= 8, "use siant-qwen-layer --help");
        const std::string_view kind = argv[1];
        const Index n = number(argv[2]), tile = number(argv[3]);
        require(n && n <= max_positions && tile && tile <= linear_width, "invalid shape");
        Image image;
        for (int i = 7; i < argc; ++i) image.offsets.push_back(number(argv[i]));
        Archive report(n);
        Decoder run{image, report, n, tile, {}, {}, {}};
        if (std::string_view(argv[4]) != "-") {
            run.abort = number(argv[4]);
            require(*run.abort < n && kind != "lm_head", "invalid fault position");
            const std::string_view site = argv[5];
            if (site == "commit") run.fault.site = Fault::Site::commit;
            else if (site == "history") run.fault.site = Fault::Site::history;
            else if (site.starts_with("tile-")) run.fault = {Fault::Site::tile, number(site.substr(5))};
            else throw std::invalid_argument("unknown fault site");
        }
        if (kind == "lm_head") run.head(argv[6]);
        else {
            require(kind == "linear_attention" || kind == "full_attention", "unknown layer");
            run.layer(kind == "linear_attention", argv[6]);
        }
        require(image.cursor == image.offsets.size(), "unused tensor offsets");
        return report.finish();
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
