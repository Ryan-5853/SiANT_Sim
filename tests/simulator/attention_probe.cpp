// Test-only, teacher-forced prefixes. Each position executes the ordinary
// paired plan up to and including the last layer-0 attention head FLUSH.
// This does not produce later-layer activations, logits, choices or timings.
#include "replay_stream.hpp"

#include <bit>
#include <cmath>
#include <sstream>

// This switch changes only the output selection and its advertised name.
// Both test targets run the same requests and inspect every attention state.
#ifdef SIANT_ALL_ATTENTION_POSITIONS
#define SIANT_ATTENTION_NAME "siant-attention-all-probe"
#else
#define SIANT_ATTENTION_NAME "siant-attention-probe"
#endif

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

std::vector<Size> tokens(const Model& model) {
    std::vector<Size> result;
    for (Size pos = 0; pos < model.capacity; ++pos) {
        char buf[8];
        std::cin.getline(buf, sizeof buf);
        check(std::cin.good(), "expected a complete LF-terminated ID");
        std::string_view text(buf, static_cast<std::size_t>(std::cin.gcount() - 1));
        check(!text.empty() && (text.size() == 1 || text.front() != '0'), "noncanonical ID");
        const auto token = number(text);
        check(token < model.vocabulary, "token out of vocabulary");
        result.push_back(token);
    }
    check(std::cin.peek() == std::char_traits<char>::eof() && !std::cin.bad(), "trailing input");
    return result;
}

void same(View a, View b, const char* message) {
    check(!a.empty() && std::ranges::equal(a, b), message);
}

View committed(const Ddr& ddr, SharedRegion region) {
    auto bytes = ddr.observe(region);
    check(bytes.size() == region.size, "uncommitted DDR row");
    return bytes;
}

// The full builder advances tickets for the unexecuted suffix as well.
// Track only window preparations present in the actual executable prefix.
void prefix(Program& plan, const Layout& layout, std::vector<Size>& generations) {
    const auto last = std::ranges::find_if(plan.marks, [](const Mark& m) {
        return m.layer == 0 && m.stage == "o_proj";
    });
    check(last != plan.marks.end() && last != plan.marks.begin() &&
          (last - 1)->stage == "attention", "missing layer-0 cut");
    const auto count = static_cast<Size>(last - plan.marks.begin());
    plan.batches.resize(count);
    plan.marks.resize(count);
    const Size length = plan.position + 1, block = layout.options.block;
    Size writes = 0, reads = 0;
    for (Size i = 0; i < count; ++i) {
        const auto& batch = plan.batches[i];
        const auto& mark = plan.marks[i];
        check(mark.layer == 0 || (!mark.layer && mark.stage == "embedding"), "non-prefix stage");
        for (const auto& op : batch.records) {
            const auto& a = op.a;
            if (op.op == Op::prefetch || op.op == Op::reserve)
                check(a[1] == ++generations.at(a[0]), "nonconsecutive window ticket");
            if (op.op != Op::prefetch && op.op != Op::flush) continue;
            const std::uint64_t address = a[2] | (std::uint64_t{a[3]} << 32);
            for (bool key : {true, false}) {
                const auto cache = layout.tensor(key ? "Kcache" : "Vcache").region;
                if (address < cache.address || address - cache.address >= cache.size) continue;
                const bool store = op.op == Op::flush;
                check(mark.head && batch.endpoint == 128 + *mark.head &&
                      mark.stage == (store ? "rotate_kv" : "attention"), "invalid KV owner");
                const Size first = store ? plan.position : mark.first_row.value();
                const Size rows = store ? 1 : mark.rows;
                check(first < length && rows && rows <= length - first, "future KV access");
                const auto target = layout.cache(key, 0, *mark.head, first, rows);
                check(address == target.address && a[4] == target.size, "wrong KV interval");
                ++(store ? writes : reads);
            }
        }
    }
    check(writes == 2 * layout.model.kv_heads && reads == writes * (1 + plan.position / block),
          "missing or redundant KV transfer");
}

struct Head {
    Size batch = 0, step = 0;
    std::optional<Size> end;
    std::string state;
};

class AttentionTap {
    const Layout& layout;
    const Model& model;
    const Ddr& ddr;
    const Size position, block, d, group;
    std::vector<Size> next;
    std::vector<std::vector<Head>> blocks;
    Bytes outputs;

    Size addr(std::string_view slot) const { return layout.local(slot).address; }
    View tensor(std::string_view id) const {
        return committed(ddr, layout.tensor(layer_name(0, id)).region);
    }
    View rope() const {
        return committed(ddr, layout.tensor("rope").slice(position, 1));
    }
    View cache(bool key, Size kv, Size first, Size rows) const {
        return committed(ddr, layout.cache(key, 0, kv, first, rows));
    }

public:
    AttentionTap(const Layout& l, const Ddr& memory, Size pos)
        : layout(l), model(l.model), ddr(memory), position(pos), block(l.options.block),
          d(model.dim), group(model.group()), next(model.kv_heads),
          blocks(1 + pos / block, std::vector<Head>(model.heads)), outputs(model.hidden * 4) {}

    // Invoked as the MCU response arrives, before its next frame can start.
    // ATT_END reads A without modifying it. No later instruction in the
    // observed batch may reuse that state or write the loaded K/V/Q rows.
    void inspect(Size id, const LogicalBatch& batch, const Mark& mark, const Endpoint& ep) {
        const auto& ops = batch.records;
        const auto& mem = ep.memory();
        const Size kv = ep.id(), first = next.at(kv);
        check(first <= position && first % block == 0, "duplicate causal block");
        const Size count = std::min(block, position + 1 - first);
        const bool final = first + count == position + 1;
        check(mark.head == kv && mark.first_row == first && mark.rows == count &&
              batch.block == first / block && ops.size() == 2 + group * (final ? 2 : 1),
              "wrong block geometry");
        for (Size j = 0; j < 2; ++j) {
            const auto address = addr(j ? "V" : "K");
            const auto& op = ops.at(j);
            check(op.op == Op::load && op.a[0] == address && op.a[3] == 4 * count * d,
                  "incomplete history load");
            same(mem.observe({address, op.a[3]}), cache(!j, kv, first, count), "wrong local K/V");
        }
        same(mem.observe({addr("P"), 4 * d}), rope(), "wrong local rotation table");
        same(mem.observe({addr("Q"), 4 * group * d}),
             tensor("q_rope").subspan(4 * kv * group * d, 4 * group * d), "wrong query group");

        const Size alpha = std::bit_cast<Size>(1.0f / std::sqrt(static_cast<float>(d)));
        for (Size j = 0; j < group; ++j) {
            const Size h = kv * group + j, state = addr("state") + 4 * j * (d + 2);
            const Size q = addr("Q") + 4 * j * d;
            auto& head = blocks.at(first / block).at(h);
            head.batch = id;
            head.step = 2 + j;
            check(ops.at(head.step) == Instruction{Op::att_step,
                  {state, q, addr("K"), addr("V"), count, d, alpha}, 1,
                  static_cast<std::uint8_t>(first ? 0 : 8)}, "ATT_STEP routing or FIRST mismatch");
            const auto raw = mem.observe({state, 4 * (d + 2)});
            check(raw.size() == 4 * (d + 2), "missing online state");
            head.state = hex(raw);
            if (final) {
                head.end = head.step + group;
                const Size output = addr("heads") + 4 * j * d;
                check(ops.at(*head.end) == Instruction{Op::att_end, {output, state, d}, 1},
                      "ATT_END routing mismatch");
                const auto y = mem.observe({output, 4 * d});
                check(y.size() == 4 * d, "missing local result");
                std::copy(y.begin(), y.end(), outputs.begin() + 4 * h * d);
            }
        }
        next[kv] += count;
    }

    void emit(std::ostream& rows, std::ostream& selections, Size count) const {
        for (auto seen : next) check(seen == position + 1, "incomplete attention prefix");
        same(outputs, tensor("heads"), "output changed after STORE/FLUSH");
        const auto values = tensor("v");
        if (position) rows << ',';
        rows << "{\"position\":" << position << ",\"batches\":" << count
             << ",\"k_raw_f32le\":\"" << hex(tensor("k_raw")) << "\",\"k_rope_f32le\":\"";
        for (Size kv = 0; kv < model.kv_heads; ++kv) {
            rows << hex(cache(true, kv, position, 1));
            same(cache(false, kv, position, 1), values.subspan(4 * kv * d, 4 * d), "V cache mismatch");
        }
        rows << "\",\"v_f32le\":\"" << hex(values)
             << "\",\"rope_table_f32le\":\"" << hex(rope()) << "\"}";
#ifdef SIANT_ALL_ATTENTION_POSITIONS
        if (position) selections << ',';
#else
        if (position != 1 && position != block - 1 && position != block &&
            position + 1 != model.capacity) return;
        if (position != 1) selections << ',';
#endif
        selections << "{\"position\":" << position << ",\"q_f32le\":\"" << hex(tensor("q"))
                   << "\",\"q_rope_f32le\":\"" << hex(tensor("q_rope"))
                   << "\",\"heads_f32le\":\"" << hex(outputs) << "\",\"blocks\":[";
        for (Size first = 0; first <= position; first += block) {
            const auto& heads = blocks.at(first / block);
            if (first) selections << ',';
            selections << "{\"first\":" << first << ",\"count\":" << std::min(block, position + 1 - first)
                       << ",\"fresh\":" << (first ? "false" : "true") << ",\"states_f32le\":\"";
            for (const auto& head : heads) selections << head.state;
            selections << "\",\"coordinates\":[";
            for (Size h = 0; h < model.heads; ++h) {
                const auto& head = heads[h];
                if (h) selections << ',';
                selections << "{\"head\":" << h << ",\"kv_head\":" << h / group
                           << ",\"node\":" << h / group << ",\"batch\":" << head.batch
                           << ",\"instruction\":" << head.step << ",\"end_instruction\":"
                           << (head.end ? std::to_string(*head.end) : "null") << '}';
            }
            selections << "]}";
        }
        selections << "]}";
    }
};

void run(const Layout& layout, const Hardware& hw, const std::filesystem::path& image) {
    const auto& model = layout.model;
    const auto ids = tokens(model);
    Policy policy;
    policy.trace = false;
    Fabric fabric(hw.storage);
    initialize(layout, fabric.ddr(), true, image);
    std::map<unsigned, Endpoint> devices;
    std::vector<Endpoint*> endpoints;
    for (std::uint8_t id = 0; id < layout.options.nodes; ++id) {
        auto& ep = devices.try_emplace(id, fabric.windows(), id, hw.pools, true, hw.records).first->second;
        for (const auto& obj : layout.locals)
            check(bool(ep.memory().allocate(obj.region, 32)), "local allocation failed");
        endpoints.push_back(&ep);
        endpoints.push_back(&devices.try_emplace(128u + id, fabric, id).first->second);
    }
    for (bool reset : {false,true})
        for (auto* ep : endpoints) {
            Runtime link(*ep, hw, policy);
            check((reset ? link.reset(1) : link.probe()).status == Status::ok, "startup failed");
        }

    std::vector<Size> generations(layout.options.windows());
    LinkHistory history;
    Size batches = 0, steps = 0, ends = 0;
    std::ostringstream rows, selections;
    for (Size pos = 0; pos < ids.size(); ++pos) {
        auto plan = plan_step(layout, hw, pos, ids[pos], generations);
        prefix(plan, layout, generations);
        for (const auto& t : layout.tensors)
            if (t.role == Role::scratch)
                check(bool(fabric.ddr().discard(t.region)), "scratch invalidation failed");
        for (Size kv = 0; kv < model.kv_heads; ++kv)
            for (bool key : {true,false})
                check(fabric.ddr().check(layout.cache(key, 0, kv, pos, 1), false).status == Status::hazard,
                      "cache row was visible too early");
        AttentionTap tap(layout, fabric.ddr(), pos);
        auto observe = [&](Size id, const LogicalBatch& batch) -> ReplyFilter {
            const auto& mark = plan.marks.at(id - 1);
            if (batch.endpoint >= 128 || mark.stage != "attention" || !mark.rows) return {};
            return [&, id](std::uint64_t attempt, Bytes&) {
                check(attempt == 1, "unexpected repetition");
                const auto& work = plan.batches.at(id - 1);
                tap.inspect(id, work, plan.marks.at(id - 1), devices.at(work.endpoint));
                return true;
            };
        };
        auto result = run_cluster(endpoints, plan.batches, hw, policy, &history, observe);
        finish_cluster(result, endpoints, fabric.windows());
        check(result.status == Status::ok && result.transactions.size() == plan.batches.size(),
              "incomplete layer-0 execution");
        for (const auto& tx : result.transactions) {
            check(tx.request_frames == 1 && tx.response_frames == 1 && tx.status == Status::ok,
                  "missing or retried frame");
            const auto frame = inspect_frame(tx.request);
            check(frame.has_value(), "invalid request");
            for (Size i = 0; i < frame->count; ++i) {
                const auto op = frame->instruction(i).op;
                steps += op == Op::att_step;
                ends += op == Op::att_end;
            }
        }
        const auto count = static_cast<Size>(result.transactions.size());
        tap.emit(rows, selections, count);
        batches += count;
    }

    std::cout << "{\"schema\":\"" SIANT_ATTENTION_NAME "-1\",\"scope\":\"embedding-through-layer0-heads\""
              << ",\"model_id\":\"" << model.id << "\",\"precision\":\"" << name(model.precision)
              << "\",\"nodes\":" << layout.options.nodes << ",\"schedule\":\"" << name(layout.options.strategy)
              << "\",\"norm_policy\":\"" << name(layout.options.norms)
              << "\",\"layer\":0,\"positions\":" << ids.size() << ",\"input_ids\":[";
    for (Size pos = 0; pos < ids.size(); ++pos) std::cout << (pos ? "," : "") << ids[pos];
    std::cout << "],\"kv_block\":" << layout.options.block << ",\"query_heads\":" << model.heads
              << ",\"kv_heads\":" << model.kv_heads << ",\"dim\":" << model.dim << ",\"batches\":" << batches
              << ",\"att_steps\":" << steps << ",\"att_ends\":" << ends << ",\"rows\":[" << rows.str()
              << "],\"selections\":[" << selections.str() << "]}\n";
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4, "usage: " SIANT_ATTENTION_NAME " MODEL PRECISION IMAGE");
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
        std::cerr << "attention probe failed: " << error.what() << '\n';
        return 2;
    }
}
