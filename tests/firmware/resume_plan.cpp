// Test-only host frame producer. It receives one token at a time, has no
// image or reference argument, and never constructs a numerical Session.
#include "../simulator/replay_stream.hpp"
#include <array>
#include <limits>

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

Size index_of(std::string_view s) {
    check(!s.empty() && (s.size() == 1 || s.front() != '0'), "noncanonical ID");
    return number(s);
}
std::string command() {
    char line[16];
    std::cin.getline(line, sizeof line);
    check(std::cin.good(), "missing, partial or oversized command");
    return {line, static_cast<std::size_t>(std::cin.gcount()-1)};
}

struct Frames {
    const Layout& layout;
    const Hardware& hardware;
    std::array<Size, 256> seq{};
    std::vector<Size> generations = std::vector<Size>(8);
    Size emitted = 0;

    void send(std::uint8_t ep, std::span<const Instruction> items) {
        check((ep & 127) < 4 && !items.empty() && items.size() <= max_records &&
              seq[ep] < std::numeric_limits<Size>::max()-1, "invalid route or count");
        std::cout << hex(encode_request({ep, 1, ++seq[ep]}, items)) << '\n';
        ++emitted;
    }
    void one(std::uint8_t ep, Instruction i) { send(ep, {&i, 1}); }

    // Each previous KV row enters the original cache by a real output
    // transaction. The temporary read-only DDR extent lies after the plan.
    void restore(Size past) {
        check(layout.ddr_bytes + 2ull*90*past*256 <= hardware.storage.ddr_bytes, "DDR budget");
        Size src = static_cast<Size>(layout.ddr_bytes);
        for (bool key : {true, false}) {
            auto local = layout.local(key ? "K" : "V");
            for (Size layer = 0; layer < 30; ++layer) {
                for (std::uint8_t node = 0; node < 3; ++node) {
                    auto fabric = static_cast<std::uint8_t>(128 + node);
                    for (Size start = 0; start < past; start += 128) {
                        const auto rows = std::min(Size{128}, past - start);
                        const auto dst = layout.cache(key, layer, node, start, rows);
                        const Size n = dst.size, target = static_cast<Size>(dst.address);
                        check(n == 256*rows && n <= local.size, "bad prefix extent");
                        const Size a = node, b = node+4u;
                        const auto g = ++generations[a], h = ++generations[b];
                        one(fabric, {Op::prefetch, {a, g, src, 0, n}});
                        one(node, {Op::load, {local.address, a, g, n}});
                        one(fabric, {Op::reserve, {b, h, n}});
                        one(node, {Op::store, {local.address, b, h, n}});
                        one(fabric, {Op::flush, {b, h, target, 0, n}});
                        src += n;
                    }
                }
            }
        }
        check(emitted == 900*((past+127)/128), "prefix frame count");
        std::cout << "{\"stream\":\"restored\",\"past\":" << past << ",\"frames\":" << emitted << "}\n" << std::flush;
    }

    void step(Size p, Size token) {
        auto program = plan_step(layout, hardware, p, token, generations);
        check(!program.batches.empty() && program.batches.size() <= 65536, "step frame budget");
        const Size before = emitted;
        for (const auto& b : program.batches) {
            for (auto parent : b.predecessors)
                check(parent && parent <= emitted-before, "order violates batch dependency");
            send(b.endpoint, b.records);
        }
        generations = program.generations;
        std::cout << "{\"stream\":\"step\",\"position\":" << p << ",\"input_id\":" << token
                  << ",\"frames\":" << emitted-before << "}\n" << std::flush;
    }
};
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 5, "usage: siant-fw-resume-plan PRECISION SCHEDULE PAST COUNT");
        const auto precision = option(argv[1], {Precision::f32, Precision::w8a8, Precision::w4a8});
        Options opts{4, 128, 128, option(argv[2], {Strategy::pipeline, Strategy::paired}), 2, NormPolicy::stream};
        const Size past = index_of(argv[3]), count = index_of(argv[4]);
        check(past < 512 && count && count <= 16 && past+count <= 512, "invalid continuation bounds");
        check(std::filesystem::is_empty("."), "expected empty private workspace");
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        std::cout.exceptions(std::ios::badbit | std::ios::failbit);
        const Hardware hw;
        const auto layout = make_layout(smollm2(precision), opts, hw);
        write_layout(layout, hw);
        std::cout << "{\"stream\":\"ready\",\"precision\":\"" << name(precision)
                  << "\",\"schedule\":\"" << name(opts.strategy) << "\",\"norm_policy\":\"stream\",\"locals\":";
        write_locals(std::cout, layout);
        std::cout << "}\n" << std::flush;
        Frames stream{layout, hw};
        check(command() == "restore", "expected restore");
        stream.restore(past);
        for (Size p = past; p < past+count; ++p) {
            const auto input = command();
            check(input.starts_with("step "), "expected one token");
            const Size token = index_of(std::string_view(input).substr(5));
            check(token < 49152, "token out of range");
            stream.step(p, token);
        }
        check(command() == "stop" && std::cin.peek() == std::char_traits<char>::eof(), "expected final stop");
        std::cout << "{\"stream\":\"done\",\"past\":" << past+count
                  << ",\"frames\":" << stream.emitted << "}\n" << std::flush;
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "resume planner: " << error.what() << '\n';
        return 2;
    }
}
