#include "check.hpp"
#include "siant/runtime.hpp"

namespace test {
using namespace siant;

void cpu_cost() {
    Hardware hw;
    const Instruction fill{Op::fill, {axi, 32, 0}};
    EQ(cycles(fill, hw), 84u);
    const Instruction gemv{Op::gemv, {dtcm, axi, dtcm+32, 2, 3}, 2};
    const auto original = cost_breakdown(gemv, hw);
    EQ(original.axi_bytes, 6u);
    EQ(original.dtcm_bytes, 11u);
    EQ(original.arithmetic_base_cycles, 12u);
    EQ(original.traffic_cycles, 9u);
    EQ(original.total_cycles, 64u);

    // For one 64-element output and state [max, denominator, sum[64]],
    // default local traffic dominates the 2d arithmetic baseline.
    const Instruction end{Op::att_end, {axi, dtcm, 64}, 1};
    const auto terminal = cost_breakdown(end, hw);
    EQ(terminal.arithmetic_base_cycles, 128u);
    EQ(terminal.axi_bytes, 256u);
    EQ(terminal.dtcm_bytes, 264u);
    EQ(terminal.traffic_cycles, 322u);
    EQ(terminal.total_cycles, 374u);
    auto alternative = std::make_shared<CpuCostProfile>();
    alternative->set(Op::att_end, 1, {6'000'000, 0});
    hw.cpu_cost = alternative;
    const auto scaled_end = cost_breakdown(end, hw);
    EQ(scaled_end.arithmetic_cycles, 768u);
    EQ(scaled_end.traffic_cycles, 322u);
    EQ(scaled_end.total_cycles, 820u);
    hw.cpu_cost.reset();

    auto profile = std::make_shared<CpuCostProfile>(1'500'001, 500'001);
    profile->set(Op::fill, 0, {2'000'001, 13});
    profile->set(Op::gemv, 2, {1, 4});
    hw.dispatch_cycles = 81;
    hw.cpu_cost = profile;
    auto c = cost_breakdown(fill, hw);
    EQ(c.scale_ppm, 2'000'001u);
    EQ(c.traffic_cycles, 49u);
    EQ(c.arithmetic_cycles, 65u);
    EQ(c.total_cycles, 159u);
    c = cost_breakdown(gemv, hw);
    EQ(c.arithmetic_cycles, 1u);
    EQ(c.traffic_cycles, 16u);
    EQ(c.total_cycles, 101u);
    EQ(cycles({Op::load_async, {axi, 0, 1, 1024, 1}}, hw), 81u);
    EQ(cycles({Op::wait, {1}}, hw), 81u);

    auto rejected = [](auto run) {
        try { run(); }
        catch (const std::invalid_argument&) { return true; }
        return false;
    };
    CHECK(rejected([] { CpuCostProfile invalid(0, 1); }));
    CHECK(rejected([] { CpuCostProfile invalid(1, 100'000'001); }));
    CHECK(rejected([&] { profile->set(Op::fill, 0, {1, 0}); }));
    CHECK(rejected([&] { profile->set(Op::wait, 0, {1, 0}); }));
    CHECK(rejected([&] { profile->set(Op::gemv, 4, {1, 0}); }));
    CHECK(rejected([&] { profile->set(Op::add, 3, {0, 0}); }));
    CHECK(rejected([&] { profile->set(Op::mul, 1, {100'000'001, 0}); }));
    auto maximum = std::make_shared<CpuCostProfile>(100'000'000, 100'000'000);
    maximum->set(Op::fill, 0, {100'000'000, UINT32_MAX});
    hw.dispatch_cycles = UINT32_MAX;
    hw.cpu_cost = maximum;
    EQ(cycles({Op::fill, {axi, UINT32_MAX}}, hw), std::uint64_t{UINT32_MAX} * 102);
}
} // namespace test
