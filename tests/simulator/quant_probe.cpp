// Test-only numerical observation of the ordinary paired C++ endpoints.
// Run an unmodified Full step, then replay its exact layer-0 frames in valid
// batch order on fresh endpoints. The replay is for values, never for timing.
#include "replay_stream.hpp"
#include "../../src/runtime/exchange.hpp"

#include <set>
#include <sstream>

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

void same(View a, View b, const char* what) {
    check(!a.empty() && std::ranges::equal(a, b), what);
}
void append(Bytes& to, View bytes) {
    to.insert(to.end(), bytes.begin(), bytes.end());
}
View read(const Memory& m, Size address, Size bytes) {
    const auto data = m.observe({address, bytes});
    check(bytes && data.size() == bytes, "unavailable local operand");
    return data;
}

class Projection {
    const Layout& layout;
    const Tensor& weight;
    const Tensor& input;
    const Tensor& dest;
    Bytes activation, codes, scale, scales, dots, results;
    std::set<Size> quantized, selected;
    std::ostringstream tiles, samples;
    Size tile_rows = 0;

    Size addr(std::string_view slot) const { return layout.local(slot).address; }

    void quantize(const Endpoint& ep, const Instruction& i, const Ddr& ddr) {
        const Size k = weight.columns;
        check(i == Instruction{Op::quantize, {addr("codes"), addr("X"), addr("U"), 1, k}, 2}
              && quantized.insert(ep.id()).second, "expected a single full-width activation");
        const auto& m = ep.memory();
        const auto x = read(m, i.a[1], 4 * k);
        const auto a = read(m, i.a[0], k);
        const auto u = read(m, i.a[2], 4);
        same(x, ddr.observe(input.region), "X differs from committed activation");
        if (activation.empty()) {
            append(activation, x);
            append(codes, a);
            append(scale, u);
        } else {
            same(activation, x, "different node inputs");
            same(codes, a, "different node activation codes");
            same(scale, u, "different node scales");
        }
    }

    void gemv(const Endpoint& ep, const Ddr& ddr, const std::vector<Instruction>& records,
              Size batch, Size index) {
        const auto& i = records.at(index);
        const Size n = i.a[3], k = weight.columns, stride = weight.stride();
        const Size shard = weight.rows / layout.options.nodes;
        const Size node = ep.id(), first = static_cast<Size>(dots.size() / 4);
        check(n && first / shard == node && n <= shard - first % shard &&
              results.size() == dots.size() && quantized.contains(node), "unexpected row order");
        if (!first) {
            tile_rows = n;
            const Size tail = (shard - 1) / n * n;
            selected = {0, n - 1, n, shard - 1, shard, weight.rows - 1};
            if (tail) selected.insert({tail - 1, tail});
        }
        const Size offset = first % shard;
        check(n == std::min(tile_rows, shard - offset), "unexpected tile length");
        const auto w = addr(offset / tile_rows % 2 ? "W_next" : "W");
        const bool packed = weight.type == Type::i4;
        if (packed)
            check(index && records.at(index - 1) ==
                  Instruction{Op::unpack4, {addr("decoded"), w, n, k}, 4}, "missing I4 unpack");
        const auto y = addr("Y") + 4 * offset, s = addr("S") + 4 * offset;
        check(i == Instruction{Op::gemv, {y, packed ? addr("decoded") : w, addr("codes"), n, k}, 2}
              && records.at(index + 1) ==
                 Instruction{Op::dequantize, {y, y, s, 1, n, addr("U")}, 3},
              "unexpected GEMV or in-place DEQUANTIZE operands");

        // GEMV retired. Y is still integer here, even when the next CPU
        // request was queued by that same completion callback.
        const auto& m = ep.memory();
        same(codes, read(m, i.a[2], k), "changed I8 activation");
        same(scale, read(m, addr("U"), 4), "changed activation scale");
        const auto stored = read(m, w, stride * n);
        const auto decoded = read(m, i.a[1], k * n);
        same(stored, ddr.observe(weight.slice(first, n)), "wrong loaded weight slice");
        const auto factors = read(m, s, 4 * n);
        const auto table = layout.tensor(weight.name + ".scale").region;
        same(factors, ddr.observe({table.address + 4 * first, 4 * n}), "wrong row scales");
        append(scales, factors);
        append(dots, read(m, y, 4 * n));
        if (first) tiles << ',';
        tiles << "{\"node\":" << node << ",\"first\":" << first << ",\"rows\":" << n
              << ",\"batch\":" << batch << ",\"instruction\":" << index << '}';
        for (auto row : selected) {
            if (row < first || row >= first + n) continue;
            if (row) samples << ',';
            samples << "{\"row\":" << row << ",\"stored\":\""
                    << hex(stored.subspan((row - first) * stride, stride))
                    << "\",\"unpacked_i8\":\"" << hex(decoded.subspan((row - first) * k, k))
                    << "\"}";
        }
    }

public:
    Projection(const Layout& l, bool q)
        : layout(l), weight(l.tensor(layer_name(0, q ? "self_attn.q_proj.weight" : "mlp.down_proj.weight"))),
          input(l.tensor(q ? "u" : "product")), dest(l.tensor(q ? layer_name(0, "q") : "down")) {}

    void retired(const Endpoint& ep, const Ddr& ddr, const std::vector<Instruction>& records,
                 Size batch, Size index) {
        const auto& i = records.at(index);
        if (i.op == Op::quantize) quantize(ep, i, ddr);
        if (i.op == Op::gemv) gemv(ep, ddr, records, batch, index);
        if (i.op == Op::dequantize) {
            check(index && records.at(index - 1).op == Op::gemv &&
                  results.size() + 4 * i.a[4] == dots.size(), "unpaired dequantization");
            append(results, read(ep.memory(), i.a[0], 4 * i.a[4]));
        }
    }
    void write(std::ostream& out, const Ddr& ddr) const {
        check(quantized.size() == layout.options.nodes && dots.size() == 4 * weight.rows &&
              dots.size() == results.size(), "incomplete projection");
        same(results, ddr.observe(dest.region), "projection differs after STORE and FLUSH");
        out << "{\"name\":\"" << weight.name << "\",\"rows\":" << weight.rows
            << ",\"columns\":" << weight.columns << ",\"activation_f32le\":\"" << hex(activation)
            << "\",\"activation_i8\":\"" << hex(codes)
            << "\",\"activation_scale_f32le\":\"" << hex(scale)
            << "\",\"weight_scales_f32le\":\"" << hex(scales)
            << "\",\"dot_i32le\":\"" << hex(dots) << "\",\"output_f32le\":\"" << hex(results)
            << "\",\"tiles\":[" << tiles.str() << "],\"samples\":[" << samples.str() << "]}";
    }
};

void check_frame(const Transaction& replay, const Transaction& original) {
    check(original.status == Status::ok && replay.status == Status::ok &&
          replay.route == original.route && original.request_frames == 1 &&
          original.response_frames == 1 && replay.request_frames == 1 &&
          replay.response_frames == 1, "failed or retried frame");
    same(replay.request, original.request, "replay request mismatch");
    same(replay.response, original.response, "replay response mismatch");
}

void checkpoints(const Layout& layout, const Ddr& ddr, const LayerSnapshot& layer) {
    auto verify = [&](SharedRegion region, const std::vector<float>& expected, Size offset = 0) {
        const auto data = ddr.observe(region);
        check(data.size() == region.size, "missing replay checkpoint");
        for (Size i = 0; i < region.size / 4; ++i)
            same(data.subspan(4 * i, 4), f32_bytes(expected.at(offset + i)), "checkpoint mismatch");
    };
    verify(layout.tensor(layer_name(0, "q")).region, layer.q);
    verify(layout.tensor(layer_name(0, "q_rope")).region, layer.q_rope);
    verify(layout.tensor(layer_name(0, "heads")).region, layer.heads);
    verify(layout.tensor(layer_name(0, "h")).region, layer.h);
    verify(layout.tensor(layer_name(0, "x")).region, layer.x);
    for (Size h = 0; h < layout.model.kv_heads; ++h) {
        verify(layout.cache(true, 0, h, 0, 1), layer.k, h * layout.model.dim);
        verify(layout.cache(false, 0, h, 0, 1), layer.v, h * layout.model.dim);
    }
}

void run(const Layout& layout, const Hardware& hw, const std::filesystem::path& image) {
    const Size token = layout.model.external ? 504 : 2;
    Policy policy;
    policy.trace = false;
    Fabric fabric(hw.storage);
    std::map<unsigned, Endpoint> endpoints;
    for (std::uint8_t id = 0; id < layout.options.nodes; ++id) {
        auto& ep = endpoints.try_emplace(id, fabric.windows(), id, hw.pools, true, hw.records).first->second;
        for (const auto& local : layout.locals)
            check(bool(ep.memory().allocate(local.region, 32)), "invalid local object");
        endpoints.try_emplace(128u + id, fabric, id);
    }
    Step step;
    {
        Session session(layout, hw, policy, true, image);
        const auto startup = session.start([&](const Transaction& tx) {
            Runtime link(endpoints.at(tx.route.endpoint), hw, policy);
            check_frame(tx.route.epoch ? link.reset(1) : link.probe(), tx);
        });
        check(startup.status == Status::ok, "startup failed");
        // Take only immutable seeds, before any workload output exists.
        for (const auto& t : layout.tensors) {
            const bool writable = t.role == Role::cache || t.role == Role::scratch;
            check(bool(fabric.ddr().allocate(t.region, writable, writable ? View{} : session.committed(t.region))),
                  "failed to seed replay DDR");
        }
        step = session.submit(token, "prefill");
        check(step.schedule.status == Status::ok && step.past_after == 1, "Full step failed");
    }

    Projection q(layout, true), down(layout, false);
    LinkHistory links;
    Size count = 0;
    for (const auto& batch : step.program.batches) {
        const auto& mark = step.program.marks.at(count);
        if (mark.layer && *mark.layer != 0) break;
        for (auto pred : batch.predecessors)
            check(pred && pred <= count, "batch order is not topological");
        const auto& tx = step.schedule.transactions.at(count++);
        auto& ep = endpoints.at(batch.endpoint);
        auto& directions = ep.is_fabric() ? links.shared : links.local.at(ep.id());
        auto* probe = mark.stage == "q_proj" ? &q : mark.stage == "down_proj" ? &down : nullptr;
        Clock clock;
        Resource command, data;
        detail::Exchange exchange(ep, hw, policy, tx.route, batch.records, {},
                                  directions, clock, command, data, count);
        exchange.start();
        for (;;) {
            const bool observe = probe && !ep.is_fabric() && ep.busy();
            const auto index = ep.index();
            if (!clock.step()) break;
            if (observe && (!ep.busy() || ep.index() != index))
                probe->retired(ep, fabric.ddr(), batch.records, count, index);
        }
        check_frame(exchange.take(), tx);
        check(!ep.busy() && ep.events_empty(), "undrained batch");
    }
    check(fabric.windows().idle(), "undrained replay windows");
    checkpoints(layout, fabric.ddr(), step.checkpoints.at(0));

    // Publish nothing on an incomplete run, including a failed final FLUSH.
    std::ostringstream json;
    json << "{\"schema\":\"siant-quant-probe-1\",\"model_id\":\"" << layout.model.id
         << "\",\"precision\":\"" << name(layout.model.precision)
         << "\",\"token\":" << token << ",\"position\":0,\"layer\":0,\"nodes\":" << layout.options.nodes
         << ",\"schedule\":\"" << name(layout.options.strategy) << "\",\"norm_policy\":\""
         << name(layout.options.norms) << "\",\"workload_batches\":" << step.program.batches.size()
         << ",\"replayed_batches\":" << count << ",\"projections\":[";
    q.write(json, fabric.ddr());
    json << ',';
    down.write(json, fabric.ddr());
    std::cout << json.str() << "]}\n";
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4, "usage: siant-quant-probe MODEL PRECISION IMAGE");
        const auto precision = option(argv[2], {Precision::w8a8, Precision::w4a8});
        const auto model = std::string_view(argv[1]) == "smollm2" ? smollm2(precision)
                                                                  : tiny(argv[1], precision);
        Options opts{4, 2, 3, Strategy::paired, 2, NormPolicy::stream};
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
        std::cerr << "quantization probe failed: " << error.what() << '\n';
        return 2;
    }
}
