// Test-only numerical observation. Stop immediately after the layer-0 x FLUSH.
// The single in-place SwiGLU frame is stepped, not rewritten. The observations
// carry no timings or claims about execution of later layers.
#include "replay_stream.hpp"
#include "../../src/runtime/exchange.hpp"

#include <sstream>

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

std::vector<Size> tokens(const Model& model) {
    std::vector<Size> ids;
    for (Size p = 0; p < model.capacity; ++p) {
        char buf[8];
        std::cin.getline(buf, sizeof buf);
        check(std::cin.good(), "expected a complete LF-terminated ID");
        std::string_view text(buf, static_cast<std::size_t>(std::cin.gcount() - 1));
        check(!text.empty() && (text.size() == 1 || text.front() != '0'), "noncanonical ID");
        auto id = number(text);
        check(id < model.vocabulary, "token out of vocabulary");
        ids.push_back(id);
    }
    check(std::cin.peek() == std::char_traits<char>::eof() && !std::cin.bad(), "trailing input");
    return ids;
}

bool transfers(const LogicalBatch& batch, Op op, SharedRegion r) {
    if (batch.records.size() != 1 || batch.records[0].op != op) return false;
    const auto& a = batch.records[0].a;
    return r.address == (a[2] | (std::uint64_t{a[3]} << 32)) && a[4] == r.size;
}

// Return the one-based ID of the only SILU frame. Its explicit predecessors
// must cover the entire earlier plan, and every later batch must depend on it.
// That makes the two cuts legal without introducing an extra dependency.
Size layer_prefix(Program& plan, const Layout& layout, std::vector<Size>& generations) {
    auto end = std::ranges::find_if(plan.marks, [](const Mark& m) { return m.layer == 1; });
    check(end != plan.marks.end() && end != plan.marks.begin() &&
          end->stage == "input_norm" && (end - 1)->stage == "ffn_residual", "wrong layer cut");
    const auto n = static_cast<Size>(end - plan.marks.begin());
    const auto x = layout.tensor(layer_name(0, "x")).region;
    check(transfers(plan.batches.at(n - 1), Op::flush, x) &&
          transfers(plan.batches.at(n), Op::prefetch, x), "layer-1 input not bound to layer-0 x");
    plan.batches.resize(n);
    plan.marks.resize(n);

    Size pivot = 0;
    for (Size i = 0; i < n; ++i) {
        const auto& batch = plan.batches[i];
        const auto& mark = plan.marks[i];
        check(mark.layer == 0 || (!mark.layer && mark.stage == "embedding"), "unexpected stage");
        for (auto pred : batch.predecessors) check(pred && pred <= i, "non-topological prefix");
        for (const auto& op : batch.records) {
            // plan_step advances tickets for all layers. Carry forward only
            // the preparations that this prefix will actually execute.
            if (op.op == Op::prefetch || op.op == Op::reserve)
                check(op.a[1] == ++generations.at(op.a[0]), "wrong window ticket");
            if (op.op == Op::silu) {
                check(!pivot && mark.stage == "swiglu" && batch.endpoint == 0,
                      "unexpected SILU owner");
                pivot = i + 1;
            }
        }
    }
    check(pivot >= 2 && pivot < n, "missing SwiGLU cut");
    std::vector<bool> before(pivot);
    before.back() = true;
    for (Size i = pivot; i; --i) {
        check(before[i-1], "independent work before SILU");
        for (auto pred : plan.batches[i-1].predecessors) before[pred-1] = true;
    }
    check(transfers(plan.batches[pivot], Op::flush, layout.tensor("product").region),
          "missing SwiGLU FLUSH");
    for (Size i = pivot; i < n; ++i) {
        const auto& preds = plan.batches[i].predecessors;
        check(!preds.empty(), "disconnected suffix");
        for (auto pred : preds)
            check((i == pivot && pred == pivot) || pred > pivot, "unexpected suffix dependency");
    }
    return pivot;
}

void same(View a, View b, const char* message) {
    check(!a.empty() && std::ranges::equal(a, b), message);
}

struct ResultRow {
    std::vector<Transaction> frames;
    Bytes silu, product;
};

class Runner {
    const Layout& layout;
    const Hardware& hw;
    Policy policy;
    Fabric fabric;
    std::map<unsigned, Endpoint> devices;
    std::vector<Endpoint*> endpoints;
    LinkHistory history;

    void cluster(ResultRow& row, std::span<const LogicalBatch> batches, bool last) {
        auto run = run_cluster(endpoints, batches, hw, policy, &history);
        if (last) finish_cluster(run, endpoints, fabric.windows());
        check(run.status == Status::ok && run.transactions.size() == batches.size(),
              "incomplete prefix");
        for (auto& tx : run.transactions) row.frames.push_back(std::move(tx));
    }

    void swiglu(ResultRow& row, const LogicalBatch& batch, Size id) {
        auto& ep = devices.at(batch.endpoint);
        const auto x = layout.local("X").address, g = layout.local("G").address;
        const Size n = layout.model.intermediate;
        const auto& ops = batch.records;
        check(ops.size() == 3 && ops[0] == Instruction{Op::silu, {x, x, n}, 1} &&
              ops[1] == Instruction{Op::mul, {x, x, g, n}, 1} && ops[2].op == Op::store &&
              ops[2].a[0] == x && ops[2].a[3] == 4*n, "wrong SwiGLU coordinates");
        const auto local = [&] { return ep.memory().observe({x, 4*n}); };
        same(local(), tensor("gate"), "wrong gate input");
        same(ep.memory().observe({g, 4*n}), tensor("up"), "wrong up input");
        Clock clock;
        Resource command, data;
        const Route route{ep.id(), ep.epoch(), ep.next_seq()};
        detail::Exchange exchange(ep, hw, policy, route, ops, {}, history.local.at(ep.id()),
                                  clock, command, data, id);
        exchange.start();
        Size retired = 0;
        for (;;) {
            const bool busy = ep.busy();
            const auto index = ep.index();
            if (!clock.step()) break;
            if (!busy || (ep.busy() && ep.index() == index)) continue;
            check(index == retired++, "unexpected instruction retirement");
            if (index < 2) {
                const auto bytes = local();
                check(bytes.size() == 4*n, "unavailable in-place result");
                auto& dest = index ? row.product : row.silu;
                dest.assign(bytes.begin(), bytes.end());
            }
        }
        check(retired == 3 && !ep.busy() && ep.events_empty(), "incomplete SwiGLU");
        row.frames.push_back(exchange.take());
    }

public:
    Runner(const Layout& l, const Hardware& hardware, const std::filesystem::path& image)
        : layout(l), hw(hardware), fabric(hw.storage) {
        policy.trace = false;
        initialize(layout, fabric.ddr(), true, image);
        for (std::uint8_t id = 0; id < layout.options.nodes; ++id) {
            auto& ep = devices.try_emplace(id, fabric.windows(), id, hw.pools, true, hw.records).first->second;
            for (const auto& obj : layout.locals)
                check(bool(ep.memory().allocate(obj.region, 32)), "local allocation failed");
            endpoints.push_back(&ep);
            endpoints.push_back(&devices.try_emplace(128u + id, fabric, id).first->second);
        }
        for (bool reset : {false, true})
            for (auto* ep : endpoints) {
                Runtime link(*ep, hw, policy);
                check((reset ? link.reset(1) : link.probe()).status == Status::ok, "startup failed");
            }
    }

    View tensor(std::string_view key) {
        const auto& t = layout.tensor(key);
        auto bytes = fabric.ddr().observe(t.region);
        check(t.type == Type::f32 && bytes.size() == t.region.size, "missing committed vector");
        return bytes;
    }

    ResultRow execute(const Program& plan, Size pivot, bool tap) {
        auto& ddr = fabric.ddr();
        for (const auto& t : layout.tensors)
            if (t.role == Role::scratch) check(bool(ddr.discard(t.region)), "scratch invalidation failed");
        for (Size kv = 0; kv < layout.model.kv_heads; ++kv)
            for (bool key : {true, false})
                check(ddr.check(layout.cache(key, 0, kv, plan.position, 1), false).status == Status::hazard,
                      "cache row was visible too early");
        ResultRow row;
        const std::span<const LogicalBatch> work(plan.batches);
        row.frames.reserve(work.size());
        if (tap) {
            cluster(row, work.first(pivot - 1), false);
            swiglu(row, work[pivot - 1], pivot);
            const auto tail = work.subspan(pivot);
            std::vector<LogicalBatch> suffix(tail.begin(), tail.end());
            // The only incoming edge is the just-retired STORE to FLUSH.
            // Rebase the remaining one-based graph indices, never the frames.
            suffix.front().predecessors.clear();
            for (auto& batch : suffix) for (auto& pred : batch.predecessors) pred -= pivot;
            cluster(row, suffix, true);
            same(row.product, tensor("product"), "MUL result differs from committed product");
        } else cluster(row, work, true);
        check(row.frames.size() == work.size(), "lost frame");
        for (std::size_t i = 0; i < work.size(); ++i) {
            const auto& tx = row.frames[i];
            check(tx.status == Status::ok && !tx.cancelled &&
                  tx.request_frames == 1 && tx.response_frames == 1 &&
                  tx.route.endpoint == work[i].endpoint &&
                  tx.request == encode_request(tx.route, work[i].records), "frame mismatch");
        }
        for (Size kv = 0; kv < layout.model.kv_heads; ++kv)
            for (bool key : {true, false}) {
                check(bool(ddr.check(layout.cache(key, 0, kv, 0, plan.position + 1), false)),
                      "incomplete layer-0 KV");
                check(ddr.check(layout.cache(key, 1, kv, plan.position, 1), false).status == Status::hazard,
                      "unexpected layer-1 KV");
            }
        return row;
    }
};

// Every Tiny run has a fresh independent control initialized in the same way.
// Preserve both histories across all positions. Compare the original uncut
// layer-0 graph against the stepped graph in stable logical batch order.
void compare(Runner& control, Runner& probe, const Program& plan, Size pivot, const ResultRow& row) {
    const auto original = control.execute(plan, pivot, false);
    for (std::size_t i = 0; i < row.frames.size(); ++i) {
        const auto& a = original.frames.at(i);
        const auto& b = row.frames[i];
        check(a.request == b.request && a.response == b.response, "tap changed request or reply");
    }
    for (auto name : {"input", "o", "u", "gate", "up", "product", "down"})
        same(control.tensor(name), probe.tensor(name), "tap changed scratch");
    for (auto name : {"heads", "h", "x"}) {
        const auto key = layer_name(0, name);
        same(control.tensor(key), probe.tensor(key), "tap changed checkpoint");
    }
}

void run(const Layout& layout, const Hardware& hw, const std::filesystem::path& image) {
    const auto& model = layout.model;
    const auto ids = tokens(model);
    Runner probe(layout, hw, image);
    std::optional<Runner> control;
    if (!model.external) control.emplace(layout, hw, image);
    std::vector<Size> generations(layout.options.windows());
    Size batches = 0;
    std::ostringstream rows, selections;
    for (Size pos = 0; pos < ids.size(); ++pos) {
        auto plan = plan_step(layout, hw, pos, ids[pos], generations);
        const auto pivot = layer_prefix(plan, layout, generations);
        const auto row = probe.execute(plan, pivot, true);
        if (control) compare(*control, probe, plan, pivot, row);
        batches += static_cast<Size>(row.frames.size());
        if (pos) {
            rows << ',';
            selections << ',';
        }
        rows << "{\"position\":" << pos << ",\"batches\":" << row.frames.size()
             << ",\"silu_batch\":" << pivot;
        for (auto name : {"heads", "h", "x"})
            rows << ",\"" << name << "_f32le\":\"" << hex(probe.tensor(layer_name(0, name))) << '"';
        rows << '}';
        selections << "{\"position\":" << pos
                   << ",\"embedding_f32le\":\"" << hex(probe.tensor("input"))
                   << "\",\"o_f32le\":\"" << hex(probe.tensor("o"))
                   << "\",\"post_norm_f32le\":\"" << hex(probe.tensor("u"))
                   << "\",\"gate_f32le\":\"" << hex(probe.tensor("gate"))
                   << "\",\"up_f32le\":\"" << hex(probe.tensor("up"))
                   << "\",\"silu_f32le\":\"" << hex(row.silu)
                   << "\",\"product_f32le\":\"" << hex(probe.tensor("product"))
                   << "\",\"down_f32le\":\"" << hex(probe.tensor("down")) << "\"}";
    }
    // Publish only after every frame and the final DDR write have succeeded.
    std::cout << "{\"schema\":\"siant-layer0-probe-1\",\"scope\":\"embedding-through-layer0-residual\""
              << ",\"model_id\":\"" << model.id << "\",\"precision\":\"" << name(model.precision)
              << "\",\"nodes\":" << layout.options.nodes << ",\"schedule\":\"" << name(layout.options.strategy)
              << "\",\"norm_policy\":\"" << name(layout.options.norms)
              << "\",\"layer\":0,\"positions\":" << ids.size() << ",\"input_ids\":[";
    for (Size pos = 0; pos < ids.size(); ++pos) std::cout << (pos ? "," : "") << ids[pos];
    std::cout << "],\"kv_block\":" << layout.options.block << ",\"hidden\":" << model.hidden
              << ",\"intermediate\":" << model.intermediate << ",\"batches\":" << batches
              << ",\"rows\":[" << rows.view() << "],\"selections\":[" << selections.view() << "]}\n";
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4, "usage: siant-layer0-probe MODEL PRECISION IMAGE");
        const auto precision = option(argv[2], {Precision::w8a8, Precision::w4a8});
        const auto model = std::string_view(argv[1]) == "smollm2" ? smollm2(precision)
                                                                  : tiny(argv[1], precision);
        Options opts{4, 4, 16, Strategy::paired, 2, NormPolicy::stream};
        std::filesystem::path image;
        if (model.external) {
            opts.tile_rows = opts.block = 128;
            image = argv[3];
            check(image.is_absolute() && std::filesystem::is_regular_file(image),
                  "expected an absolute path to the verified image");
        } else check(std::string_view(argv[3]) == "-", "Tiny expects - for IMAGE");
        std::cout.exceptions(std::ios::failbit | std::ios::badbit);
        const Hardware hw;
        run(make_layout(model, opts, hw), hw, image);
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "layer-0 probe failed: " << error.what() << '\n';
        return 2;
    }
}
