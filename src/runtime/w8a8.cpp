#include "siant/w8a8.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <chrono>
#include <stdexcept>

namespace siant {
namespace {
// Host-only synthetic inputs. Timing allocates the same logical objects with
// no tensor values. Nothing here is visible to the MCU through a pointer.
void load_model(Ddr& ddr, const W8Plan& p, bool numeric) {
    Bytes w, x, s, u;
    if (numeric) {
        w.resize(p.w.size);
        x.resize(p.x.size);
        s.reserve(p.s.size);
        for (std::uint32_t row = 0; row < p.workload.rows; ++row) {
            const auto a = static_cast<int>(row % 5) - 2;
            for (std::uint32_t k = 0; k < width; ++k)
                w[row * width + k] = static_cast<std::uint8_t>(a + static_cast<int>(k % 2));
            const auto bytes = f32_bytes(static_cast<float>(1 + row % 7) / 8);
            s.insert(s.end(), bytes.begin(), bytes.end());
        }
        for (std::uint32_t k = 0; k < width; ++k) x[k] = static_cast<std::uint8_t>(1 + k % 2);
        const auto bytes = f32_bytes(0.5f);
        u.assign(bytes.begin(), bytes.end());
    }
    if (!ddr.allocate(p.w, false, w) || !ddr.allocate(p.x, false, x) ||
        !ddr.allocate(p.s, false, s) || !ddr.allocate(p.u, false, u) ||
        !ddr.allocate(p.y, true))
        throw std::invalid_argument("invalid W8A8 DDR allocation table");
}

void verify(const W8Plan& plan, const Ddr& ddr, std::span<Endpoint* const> devices, W8Result& result) {
    // The FP32 result MUST come from committed DDR. Inspect local I32 sums
    // independently, after the schedule, to distinguish integer and scale errors.
    auto values = ddr.observe(plan.y);
    result.output.assign(values.begin(), values.end());
    result.partial.reserve(plan.workload.rows);
    for (const auto& part : plan.partitions) {
        auto sums = devices[part.node]->memory().observe(part.local("D"));
        for (std::uint32_t i = 0; i < part.rows; ++i) {
            const auto row = part.first + i;
            const auto a = static_cast<int>(row % 5) - 2;
            const auto expected = 2048 * (3 * a + 2);
            const auto scaled = static_cast<float>(expected * static_cast<int>(row % 7 + 1)) / 16;
            result.partial.push_back(read_i32(sums, i));
            if (!result.mismatch && (result.partial.back() != expected ||
                                     read_f32(values, row) != scaled)) result.mismatch = row;
        }
    }
    result.checked = true;
}
} // namespace

W8Result execute_plan(const W8Plan& plan, const Hardware& hw, Policy policy, bool numeric) {
    Fabric fabric(hw.storage, numeric);
    load_model(fabric.ddr(), plan, numeric);
    std::vector<std::unique_ptr<Endpoint>> owned;
    std::vector<Endpoint*> devices;
    for (const auto& partition : plan.partitions) {
        const auto node = static_cast<std::uint8_t>(partition.node);
        auto mcu = std::make_unique<Endpoint>(fabric.windows(), node, hw.pools, numeric, hw.records);
        for (const auto& binding : partition.locals)
            if (!mcu->memory().allocate(binding.region, binding.alignment))
                throw std::invalid_argument("overlapping or oversized local W8A8 object");
        devices.push_back(mcu.get());
        owned.push_back(std::move(mcu));
    }
    for (const auto& partition : plan.partitions) {
        auto control = std::make_unique<Endpoint>(fabric, static_cast<std::uint8_t>(partition.node));
        devices.push_back(control.get());
        owned.push_back(std::move(control));
    }

    W8Result result;
    for (const bool resetting : {false, true}) {
        result.stage = resetting ? "reset" : "probe";
        for (auto* endpoint : devices) {
            Runtime link(*endpoint, hw, policy);
            auto init = resetting ? link.reset(1) : link.probe();
            if (init.status != Status::ok) {
                result.schedule.status = init.status;
                result.schedule.elapsed = init.elapsed;
                result.schedule.transactions.push_back(std::move(init));
                return result;
            }
        }
    }
    result.stage = "workload";
    // Resource summaries require internal observations even if the optional
    // event files are disabled. This never changes the scheduler's inputs.
    policy.trace = true;
    auto started = std::chrono::steady_clock::now();
    result.schedule = run_cluster(devices, plan.batches, hw, policy);
    const auto wall = std::chrono::steady_clock::now() - started;
    result.wall_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(wall).count();
    if (result.schedule.status != Status::ok) return result;
    if (!fabric.windows().idle() || !fabric.ddr().check(plan.y, false) ||
        std::any_of(devices.begin(), devices.end(), [](const auto* ep) {
            return ep->busy() || !ep->events_empty() || ep->state() != State::ready;
        })) {
        result.schedule.status = Status::plan;
        return result;
    }
    if (numeric) verify(plan, fabric.ddr(), devices, result);
    return result;
}
} // namespace siant
