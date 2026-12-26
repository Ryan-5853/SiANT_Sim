#include "siant/endpoint.hpp"
#include "siant/dot.hpp"
#include "siant/kernel.hpp"

#include <algorithm>
#include <set>

namespace siant {
Check Endpoint::fields(const Instruction& inst) const {
    const auto op = inst.op;
    const Check unsupported{Status::opcode, static_cast<std::uint8_t>(op)};
    std::size_t used = 0;
    if (op != Op::reset && op != Op::report) {
        if (is_fabric()) {
            switch (op) {
            case Op::prefetch: case Op::flush: used = 5; break;
            case Op::reserve: used = 3; break;
            case Op::drop: used = 2; break;
            default: return unsupported;
            }
        } else if (op == Op::fill || op == Op::copy) used = 3;
        else if (op != Op::nop && op != Op::halt) {
            if (!windows_) return unsupported; // P1-only MCU
            if (is_kernel(op)) {
                Kernel layout;
                return kernel_layout(inst, layout);
            }
            if (op == Op::dequantize) {
                DequantLayout layout;
                return dequant_layout(inst, layout);
            }
            if (is_dot(op)) {
                DotLayout layout;
                return dot_layout(inst, layout);
            }
            if (op == Op::signal || op == Op::wait) used = 1;
            else if (is_dma(op)) used = is_async(op) ? 5 : 4;
            else return unsupported;
        }
    }
    if (inst.fmt) return {Status::format, 1};
    if (inst.flags) return {Status::format, 2};
    if (inst.reserved) return {Status::format, 3};
    for (std::size_t i = used; i < inst.a.size(); ++i)
        if (inst.a[i]) return {Status::format, static_cast<std::uint32_t>(4 + 4 * i)};
    if (op == Op::fill) {
        if (!inst.a[1]) return {Status::shape, 1};
        if (inst.a[2] > 255) return {Status::shape, 2};
    }
    if (op == Op::copy && !inst.a[2]) return {Status::shape, 2};
    if (is_dma(op) && !inst.a[3]) return {Status::shape, 3};
    return {};
}

Result Endpoint::preflight(const FrameView& frame) const {
    // Simulate only ownership and write sets, never tensor values. A transfer
    // that could finish early remains exclusive until the matching WAIT.
    std::vector<Region> writes;
    std::array<EventSlot, 8> events{};
    std::set<std::uint32_t> used_windows;
    auto queries = queries_;
    const auto accessible = [&](Region r, bool write = false, bool state_access = false) -> Check {
        if (auto c = memory_.writable(r); !c) return c;
        for (const auto& [_, active] : queries) {
            if (overlaps(active.state, r) && !(state_access && active.state == r))
                return {Status::hazard, std::max(r.address, active.state.address)};
            if (write && overlaps(active.query, r))
                return {Status::hazard, std::max(r.address, active.query.address)};
        }
        for (auto& event : events) {
            if (event.occupied && event.line.size && overlaps(event.line, r))
                return {Status::hazard, std::max(event.line.address, r.address)};
        }
        return {};
    };
    const auto check_one = [&](const Instruction& inst, std::uint16_t i) -> Check {
        const auto& a = inst.a;
        const auto op = inst.op;
        if (auto c = fields(inst); !c) return c;
        if (((op == Op::report || op == Op::reset) && frame.count != 1) ||
            (op == Op::halt && i + 1 != frame.count))
            return {Status::state, static_cast<std::uint32_t>(state_)};
        if (op == Op::report || op == Op::reset) return {};
        if (is_fabric()) return fabric_->validate(frame.route, inst);

        if (op == Op::signal || op == Op::wait || is_async(op)) {
            auto slot = is_async(op) ? a[4] : a[0];
            if (!slot || slot > events.size()) return {Status::event, slot};
            auto& e = events[slot - 1];
            if (e.occupied != (op == Op::wait)) return {Status::event, slot};
            if (op == Op::wait) {
                e = {};
                return {};
            }
            if (op == Op::signal) {
                e = {true, true, {}, i};
                return {};
            }
        }
        if (op == Op::fill || op == Op::copy) {
            const Region dest{a[0], op == Op::fill ? a[1] : a[2]};
            if (auto c = accessible(dest, true); !c) return c;
            if (op == Op::copy) {
                const Region src{a[1], a[2]};
                if (auto c = accessible(src); !c) return c;
                if (auto c = memory_.can_copy(a[0], src, writes); !c) return c;
            }
            writes.push_back(dest);
        } else if (is_kernel(op)) {
            Kernel k;
            if (auto c = kernel_layout(inst, k); !c) return c;
            const bool step = op == Op::att_step, end = op == Op::att_end;
            const auto state = k.operands[end ? 1 : 0];
            const auto active = queries.find(state.address);
            if (step || end) {
                const bool first = step && inst.flags;
                if (first != (active == queries.end())) return {Status::hazard, state.address};
                if (!first && (active->second.state != state ||
                    (step && (active->second.query != k.operands[1] || a[6] != active->second.alpha))))
                    return {Status::hazard, state.address};
            }
            for (unsigned arg = 0; arg < k.operands.size(); ++arg) {
                auto r = k.operands[arg];
                if (!r.size) continue;
                const bool owns = (step && arg == 0) || (end && arg == 1);
                if (auto c = accessible(r, k.writes_arg(arg), owns); !c) return c;
            }
            if (auto c = check_kernel(k, memory_, writes); !c) return c;
            if (end) queries.erase(active);
            if (step && inst.flags) queries.emplace(a[0], Query{state, k.operands[1], a[6]});
            for (unsigned arg = 0; arg < k.operands.size(); ++arg)
                if (k.writes_arg(arg)) writes.push_back(k.operands[arg]);
        } else if (is_dot(op)) {
            DotLayout layout;
            if (auto c = dot_layout(inst, layout); !c) return c;
            for (auto r : {layout.dest, layout.matrix, layout.vector})
                if (auto c = accessible(r, r == layout.dest); !c) return c;
            if (auto c = check_dot(layout, memory_, writes); !c) return c;
            writes.push_back(layout.dest);
        } else if (op == Op::dequantize) {
            DequantLayout layout;
            if (auto c = dequant_layout(inst, layout); !c) return c;
            for (auto r : {layout.dest, layout.input, layout.scale, layout.activation}) {
                if (!r.size) continue;
                if (auto c = accessible(r, r == layout.dest); !c) return c;
            }
            if (auto c = check_dequant(layout, memory_, writes); !c) return c;
            writes.push_back(layout.dest);
        } else if (is_dma(op)) {
            const Region local{a[0], a[3]};
            if (auto c = memory_.dma_range(local); !c) return c;
            if (auto c = accessible(local, is_load(op)); !c) return c;
            if (!is_load(op))
                if (auto c = memory_.readable(local, writes); !c) return c;
            if (auto c = windows_->check_dma(frame.route, inst); !c) return c;
            if (!used_windows.insert(a[1]).second) return {Status::window, a[1]};
            if (is_load(op)) writes.push_back(local);
            if (is_async(op)) events[a[4] - 1] = {true, false, cache_lines(local), i};
        }
        return {};
    };
    for (std::uint16_t i = 0; i < frame.count; ++i)
        if (auto c = check_one(frame.instruction(i), i); !c)
            return {c.status, i, 0, c.detail};
    for (std::uint32_t j = 0; j < events.size(); ++j)
        if (events[j].occupied) return {Status::event, events[j].origin, 0, j + 1};
    return {};
}
} // namespace siant
