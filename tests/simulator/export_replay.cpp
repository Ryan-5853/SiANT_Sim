// Test-only export. All protocol frames come from the real scheduler and
// endpoints. Neither the firmware interpreter nor its results are linked here.
#include "siant/session.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <charconv>
#include <fstream>
#include <iostream>
#include <stdexcept>

namespace {
using namespace siant;
using namespace siant::llama;
using std::to_string;

void check(bool valid, const char* message) {
    if (!valid) throw std::runtime_error(message);
}
Size number(std::string_view text) {
    Size n{};
    auto [pos, err] = std::from_chars(text.data(), text.data() + text.size(), n);
    check(err == std::errc{} && pos == text.data() + text.size(), "invalid token ID");
    return n;
}
template<typename T> T option(std::string_view text, std::initializer_list<T> choices) {
    for (auto item : choices) if (name(item) == text) return item;
    throw std::invalid_argument("unknown replay option");
}

std::ofstream file(const char* path) {
    if (std::filesystem::exists(path)) throw std::runtime_error("replay already exists");
    std::ofstream out;
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out.open(path, std::ios::binary);
    return out;
}
bool writable(const Tensor& t) {
    return t.role == Role::cache || t.role == Role::scratch;
}
void write_layout(const Layout& layout, const Hardware& hw) {
    auto out = file("layout.json");
    out << std::boolalpha << "{\"nodes\":" << layout.options.nodes
        << ",\"axi_bytes\":" << hw.pools.axi_bytes << ",\"dtcm_bytes\":" << hw.pools.dtcm_bytes
        << ",\"windows\":" << hw.storage.windows << ",\"window_bytes\":" << hw.storage.window_bytes
        << ",\"ddr_bytes\":" << layout.ddr_bytes << ",\"objects\":[";
    bool comma = false;
    for (const auto& t : layout.tensors) {
        if (comma) out << ',';
        comma = true;
        out << "{\"offset\":" << t.region.address << ",\"bytes\":" << t.region.size
            << ",\"writable\":" << writable(t) << '}';
    }
    out << "]}\n";
    out.close();
}

struct Export {
    const Layout& layout;
    Session& session;
    std::ofstream out = file("replay.jsonl");
    std::uint64_t batches = 0, seed_bytes = 0, read_bytes = 0, commands = 0;

    // Labels and commands use only names from the fixed model and literal
    // strings, decimal integers and hexadecimal encodings.
    void line(const std::string& command, const std::string& expected, const std::string& label) {
        check(label.find_first_of("\"\\\r\n") == std::string::npos, "invalid replay label");
        out << "{\"command\":\"" << command << "\",\"expected\":\"" << expected
            << "\",\"label\":\"" << label << "\"}\n";
        ++commands;
    }
    void frame(const Transaction& tx, std::string label) {
        check(tx.status == Status::ok && tx.request_frames == 1 && tx.response_frames == 1 &&
              !tx.cancelled, "replay requires a successful single-attempt transaction");
        line(hex(tx.request), hex(tx.response), label + " ep=" + to_string(tx.route.endpoint) +
             " seq=" + to_string(tx.route.seq));
    }
    void chunks(SharedRegion r, std::string label, bool seed) {
        const auto raw = session.committed(r);
        check(raw.size() == r.size, "invalid replay memory range");
        for (std::size_t i = 0; i < raw.size(); i += 65536) {
            const auto data = raw.subspan(i, std::min<std::size_t>(raw.size() - i, 65536));
            auto offset = to_string(r.address + i);
            if (seed) {
                line("W " + offset + " " + hex(data), "ok", label + " +" + to_string(i));
                seed_bytes += data.size();
            } else {
                line("R " + offset + " " + to_string(data.size()), hex(data), label + " +" + to_string(i));
                read_bytes += data.size();
            }
        }
    }
    void start() {
        const auto startup = session.start([&](const Transaction& tx) {
            frame(tx, tx.route.epoch == 0 ? "REPORT" : "RESET");
        });
        check(startup.status == Status::ok, "startup failed");
        for (const auto& t : layout.tensors)
            if (!writable(t)) chunks(t.region, "seed " + t.name, true);
    }
    void verify(SharedRegion r, std::span<const float> values, std::string label) {
        const auto raw = session.committed(r);
        check(raw.size() == 4 * values.size(), "wrong checkpoint length");
        for (std::size_t i = 0; i < values.size(); ++i) {
            const auto bytes = f32_bytes(values[i]);
            check(std::equal(bytes.begin(), bytes.end(), raw.begin() + 4 * i),
                  "snapshot disagrees with DDR");
        }
        chunks(r, std::move(label), false);
    }
    void position(Size token) {
        const Size p = session.past();
        const auto step = session.submit(token, "prefill");
        check(step.schedule.status == Status::ok && session.past() == p + 1,
              "uncommitted replay position");
        const auto prefix = "p=" + to_string(p) + " ";
        // This is a legal serialization for a functional comparison. Independent
        // endpoints can overlap in simulation. Do not assign times from file order.
        for (Size i = 0; i < step.program.batches.size(); ++i) {
            const auto& b = step.program.batches[i];
            for (auto parent : b.predecessors)
                check(parent && parent <= i, "replay order would violate a dependency");
            const auto& mark = step.program.marks.at(i);
            const auto& tx = step.schedule.transactions.at(i);
            check(tx.route.endpoint == b.endpoint && tx.request == encode_request(tx.route, b.records),
                  "transaction does not match its logical batch");
            frame(tx, prefix + "batch=" + to_string(++batches) +
                (mark.layer ? " layer=" + to_string(*mark.layer) : "") + " " + mark.stage +
                (mark.tensor.empty() ? "" : " " + mark.tensor));
        }
        for (Size l = 0; l < layout.model.layers; ++l) {
            const auto& snap = step.checkpoints.at(l);
            auto field = [&](std::string_view suffix, const std::vector<float>& values) {
                auto id = layer_name(l, suffix);
                verify(layout.tensor(id).region, values, prefix + id);
            };
            field("q", snap.q);
            field("q_rope", snap.q_rope);
            for (Size h = 0; h < layout.model.kv_heads; ++h) {
                const auto d = layout.model.dim;
                for (bool key : {true, false}) {
                    const auto row = std::span(key ? snap.k : snap.v).subspan(h * d, d);
                    verify(layout.cache(key, l, h, p, 1), row, prefix + layer_name(l, key ? "k" : "v")
                           + " head=" + to_string(h));
                }
            }
            field("heads", snap.heads);
            field("h", snap.h);
            field("x", snap.x);
        }
        verify(layout.tensor("logits").region, step.logits, prefix + "logits");
    }
};
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc >= 7, "use siant-export-replay --help");
        const Hardware hw;
        const auto precision = option(argv[2], {Precision::f32, Precision::w8a8, Precision::w4a8});
        auto model = std::string_view(argv[1]) == "smollm2" ? smollm2(precision)
                                                             : tiny(argv[1], precision);
        Options opts;
        opts.strategy = option(argv[3], {Strategy::serial, Strategy::row_sharded,
                                         Strategy::batched, Strategy::pipeline, Strategy::paired});
        opts.norms = option(argv[4], {NormPolicy::stream, NormPolicy::distributed, NormPolicy::resident});
        opts.windows_per_node = opts.grouped() ? 2 : 1;
        if (model.external) opts.tile_rows = opts.block = 128;
        check(static_cast<Size>(argc - 6) <= model.capacity, "replay exceeds context");
        auto layout = make_layout(model, opts, hw);
        auto image = std::string_view(argv[5]) == "-" ? "" : argv[5];
        Session session(layout, hw, Policy{}, true, image);
        write_layout(layout, hw);
        Export replay{layout, session};
        replay.start();
        for (int i = 6; i < argc; ++i) replay.position(number(argv[i]));
        replay.out.close();
        std::cout << "{\"model_id\":\"" << model.id << "\",\"positions\":" << session.past()
                  << ",\"kv_block\":" << opts.block << ",\"tile_rows\":" << opts.tile_rows
                  << ",\"windows_per_node\":" << opts.windows_per_node
                  << ",\"ddr_capacity_bytes\":" << hw.storage.ddr_bytes
                  << ",\"workload_batches\":" << replay.batches
                  << ",\"commands\":" << replay.commands << ",\"seed_bytes\":" << replay.seed_bytes
                  << ",\"checkpoint_bytes\":" << replay.read_bytes << ",\"locals\":[";
        bool comma = false;
        for (const auto& local : layout.locals) {
            if (comma) std::cout << ',';
            comma = true;
            std::cout << "{\"id\":\"" << local.name << "\",\"address\":" << local.region.address
                      << ",\"bytes\":" << local.region.size
                      << ",\"allocated_bytes\":" << local.occupied << '}';
        }
        std::cout << "]}\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "cannot export replay: " << error.what() << '\n';
        return 2;
    }
}
