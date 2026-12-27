// Only the current token can be supplied. No seek, restore, weights, reference,
// mmap or checkpoint interface belongs in this continuous planner.
#include "../simulator/replay_stream.hpp"
#include <array>

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

Size read_id(std::string_view s) {
    check(!s.empty() && (s.size() == 1 || s.front() != '0'), "noncanonical integer");
    return number(s);
}

std::string line() {
    char buffer[16];
    std::cin.getline(buffer, sizeof buffer);
    check(std::cin.good(), "missing, partial or oversized command");
    return {buffer, static_cast<std::size_t>(std::cin.gcount()-1)};
}

void continuous(std::string_view precision, std::string_view schedule, Size count) {
    check(count && count <= 512 && std::filesystem::is_empty("."), "expected 1..512 positions and private cwd");
    const auto type = option(precision, {Precision::f32, Precision::w8a8, Precision::w4a8});
    Options opts{4, 128, 128, option(schedule, {Strategy::pipeline, Strategy::paired}), 2, NormPolicy::stream};
    const Hardware hw;
    const auto layout = make_layout(smollm2(type), opts, hw);
    write_layout(layout, hw);
    std::cout << "{\"stream\":\"ready\",\"precision\":\"" << name(type)
              << "\",\"schedule\":\"" << name(opts.strategy) << "\",\"norm_policy\":\"stream\",\"locals\":";
    write_locals(std::cout, layout);
    std::cout << "}\n" << std::flush;

    constexpr std::array<Size, 5> prompt{504, 3575, 282, 4649, 314};
    std::array<Size, 256> sequences{};
    std::vector<Size> generations(8);
    Size frames = 0;
    for (Size pos = 0; pos < count; ++pos) {
        auto input = line();
        check(input.starts_with("step "), "expected next token");
        const auto token = read_id(std::string_view(input).substr(5));
        check(token && token < 49152 && (pos >= prompt.size() || token == prompt[pos]), "unexpected input");
        auto program = plan_step(layout, hw, pos, token, generations);
        check(!program.batches.empty() && program.batches.size() <= 65536, "step frame budget");
        const Size before = frames;
        for (const auto& b : program.batches) {
            for (auto parent : b.predecessors)
                check(parent && parent <= frames-before, "batch order violates dependency");
            const auto ep = b.endpoint;
            check((ep & 127) < 4 && !b.records.empty() && b.records.size() <= max_records, "unexpected endpoint");
            std::cout << hex(encode_request({ep, 1, ++sequences[ep]}, b.records)) << '\n';
            ++frames;
        }
        generations = program.generations;
        std::cout << "{\"stream\":\"step\",\"position\":" << pos << ",\"input_id\":" << token
                  << ",\"frames\":" << frames-before << "}\n" << std::flush;
    }
    check(line() == "stop" && std::cin.peek() == std::char_traits<char>::eof(), "missing termination");
    std::cout << "{\"stream\":\"done\",\"positions\":" << count
              << ",\"frames\":" << frames << "}\n" << std::flush;
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4, "usage: siant-fw-steady-plan PRECISION SCHEDULE POSITIONS");
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        std::cout.exceptions(std::ios::badbit | std::ios::failbit);
        continuous(argv[1], argv[2], read_id(argv[3]));
        return 0;
    } catch (const std::exception& failure) {
        std::cerr << "steady planner: " << failure.what() << '\n';
        return 2;
    }
}
